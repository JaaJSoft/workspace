import io
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from pydantic import ValidationError

from workspace.ai.services.confirmation import APPROVING_OPTION
from workspace.ai.tests.agents import asked_text, run_tool, tool_context
from workspace.ai.tests.confirmations import answer
from workspace.ai.tool_registry import ToolError
from workspace.files.ai_tools import (
    FilesToolProvider,
    FindFilesParams,
    ReadFileParams,
)
from workspace.files.models import File, FileScan, FileShare
from workspace.files.services import tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.shortcuts import create_shortcut
from workspace.files.services.trash import trash_item
from workspace.files.tests.rasters import dng_bytes, heic_bytes
from workspace.files.tests.test_scan_enforcement import BLOCKING
from workspace.users.services.settings import set_setting

User = get_user_model()


class FindFilesTimezoneTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tzfiles", password="pw")

    def tearDown(self):
        cache.clear()

    def test_updated_at_rendered_in_user_timezone(self):
        f = File.objects.create(
            owner=self.user,
            name="boundary-report.txt",
            node_type=File.NodeType.FILE,
        )
        # 23:30 UTC on Jan 31 is already Feb 1 in Paris.
        File.objects.filter(pk=f.pk).update(
            updated_at=datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
        )
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        result = FilesToolProvider().find_files(
            tool_context(user=self.user), FindFilesParams(name="boundary-report")
        )
        [hit] = json.loads(result)["items"]
        self.assertEqual(hit["updated_at"], "2026-02-01 00:30")


class FindFilesScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.team = Group.objects.create(name="Team")
        self.user.groups.add(self.team)

    def tearDown(self):
        cache.clear()

    def _search(self, query):
        return json.loads(
            FilesToolProvider().find_files(
                tool_context(user=self.user), FindFilesParams(name=query)
            )
        )["items"]

    def test_group_folder_files_are_found(self):
        root = File.objects.create(
            owner=self.bob,
            name="Team files",
            node_type=File.NodeType.FOLDER,
            group=self.team,
        )
        File.objects.create(
            owner=self.bob,
            name="budget.xlsx",
            node_type=File.NodeType.FILE,
            group=self.team,
            parent=root,
        )
        [hit] = self._search("budget")
        self.assertEqual(hit["parent_folder"], "Team files")
        self.assertFalse(hit["shared_with_me"])

    def test_a_file_shared_with_the_user_is_found_without_its_owners_folder(self):
        folder = File.objects.create(
            owner=self.bob, name="Bob private", node_type=File.NodeType.FOLDER
        )
        doc = File.objects.create(
            owner=self.bob,
            name="budget.xlsx",
            node_type=File.NodeType.FILE,
            parent=folder,
        )
        FileShare.objects.create(file=doc, shared_by=self.bob, shared_with=self.user)
        [hit] = self._search("budget")
        self.assertEqual(hit["uuid"], str(doc.uuid))
        self.assertEqual(hit["parent_folder"], "")
        self.assertTrue(hit["shared_with_me"])

    def test_a_group_file_under_a_private_folder_does_not_name_it(self):
        folder = File.objects.create(
            owner=self.bob, name="Bob private", node_type=File.NodeType.FOLDER
        )
        File.objects.create(
            owner=self.bob,
            name="budget.xlsx",
            node_type=File.NodeType.FILE,
            group=self.team,
            parent=folder,
        )
        [hit] = self._search("budget")
        self.assertEqual(hit["parent_folder"], "")
        self.assertTrue(hit["shared_with_me"])

    def test_query_ignores_accents_and_case(self):
        doc = File.objects.create(
            owner=self.user, name="Résumé.pdf", node_type=File.NodeType.FILE
        )
        for query in ("resume", "RÉSUMÉ"):
            [hit] = self._search(query)
            self.assertEqual(hit["uuid"], str(doc.uuid))

    def test_another_users_unshared_file_stays_hidden(self):
        File.objects.create(
            owner=self.bob, name="budget.xlsx", node_type=File.NodeType.FILE
        )
        self.assertEqual(
            FilesToolProvider().find_files(
                tool_context(user=self.user), FindFilesParams(name="budget")
            ),
            "No file matches.",
        )


class ReadFileToolTests(TestCase):
    """What the assistant is handed for a file it has just found."""

    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="pw")

    def _read(self, name, mime, payload):
        from django.core.files.base import ContentFile

        from workspace.files.ai_tools import ReadFileParams

        file_obj = File.objects.create(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type=mime,
            size=len(payload),
            content=ContentFile(payload, name=name),
        )
        return FilesToolProvider().read_file(
            tool_context(user=self.user), ReadFileParams(uuid=file_obj.uuid)
        )

    def test_a_document_comes_back_as_its_prose(self):
        from workspace.common.documents import extraction
        from workspace.common.tests.office_fixtures import make_docx

        result = self._read(
            "minutes.docx", extraction.DOCX, make_docx(["the treasurer resigned"])
        )
        self.assertIn("minutes.docx", result)
        self.assertIn("treasurer", result)

    def test_a_pdf_is_read_rather_than_handed_over_as_its_source(self):
        # An uncompressed PDF decodes as UTF-8, so a reader that only decoded
        # would hand the model "%PDF-1.4 ... /Type /Catalog" and call it text.
        from workspace.common.tests.pdf_fixtures import make_pdf

        result = self._read(
            "report.pdf", "application/pdf", make_pdf(["quarterly budget"])
        )
        self.assertIn("quarterly budget", result)
        self.assertNotIn("/Type /Catalog", result)

    def test_a_scan_says_it_has_nothing_to_show(self):
        from workspace.common.tests.pdf_fixtures import make_pdf

        with self.assertRaises(ToolError) as caught:
            self._read("scan.pdf", "application/pdf", make_pdf([""]))
        self.assertEqual(
            caught.exception.reason, 'Cannot read "scan.pdf": unsupported file type.'
        )

    def test_an_svg_is_handed_over_as_a_picture_of_it(self):
        # A backend decodes rasters only: sent as it is, an SVG fails the request.
        result = self._read(
            "plan.svg",
            "image/svg+xml",
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            b'<rect width="5" height="5"/></svg>',
        )

        (image,) = result.content
        self.assertEqual(image.media_type, "image/png")

    def test_a_photo_no_backend_decodes_is_handed_over_as_a_jpeg(self):
        for name, mime, payload in (
            ("photo.heic", "image/heif", heic_bytes()),
            ("photo.dng", "image/x-adobe-dng", dng_bytes()),
        ):
            with self.subTest(name=name):
                (image,) = self._read(name, mime, payload).content
                self.assertEqual(image.media_type, "image/jpeg")
                self.assertTrue(image.data.startswith(b"\xff\xd8\xff"))

    def test_a_photo_to_convert_is_not_cut_where_one_sent_as_it_is_would_be(self):
        # A camera RAW weighs tens of megabytes, and cut short it is no picture.
        with patch("workspace.files.services.content_reading.IMAGE_MAX_BYTES", 100):
            result = self._read("photo.dng", "image/x-adobe-dng", dng_bytes())

        self.assertEqual(result.content[0].media_type, "image/jpeg")

    def test_an_image_too_heavy_to_send_is_handed_over_whole_and_smaller(self):
        # Cut at the limit, it would show its top only, or fail the request.
        buffer = io.BytesIO()
        Image.effect_noise((3000, 1500), 80).save(buffer, format="PNG")
        payload = buffer.getvalue()

        with patch("workspace.files.services.content_reading.IMAGE_MAX_BYTES", 1000):
            (image,) = self._read("scan.png", "image/png", payload).content

        self.assertEqual(image.media_type, "image/jpeg")
        with Image.open(io.BytesIO(image.data)) as shown:
            shown.load()
            self.assertEqual(shown.size, (2048, 1024))

    def test_an_image_under_the_limit_is_handed_over_as_it_is(self):
        buffer = io.BytesIO()
        Image.new("RGB", (64, 48)).save(buffer, format="PNG")

        (image,) = self._read("dot.png", "image/png", buffer.getvalue()).content

        self.assertEqual(image.data, buffer.getvalue())

    def test_an_image_too_large_to_scale_down_is_refused_as_such(self):
        buffer = io.BytesIO()
        Image.new("RGB", (64, 48)).save(buffer, format="PNG")
        png = buffer.getvalue()
        reading = "workspace.files.services.content_reading"
        for limit, name, mime, payload in (
            (f"{reading}.DRAWN_IMAGE_MAX_BYTES", "a.png", "image/png", png),
            (f"{reading}.DRAWN_IMAGE_MAX_BYTES", "a.dng", "image/x-adobe-dng", png),
            (
                "workspace.ai.services.vision.SVG_MAX_BYTES",
                "a.svg",
                "image/svg+xml",
                png,
            ),
        ):
            with (
                self.subTest(name=name),
                patch(limit, 10),
                self.assertRaises(ToolError) as caught,
            ):
                self._read(name, mime, payload)
            self.assertIn("too large", caught.exception.reason)

        # Light enough, with more pixels than may be decoded.
        with (
            patch(f"{reading}.IMAGE_MAX_BYTES", 10),
            patch("workspace.files.services.ai_edits.DOWNLOAD_MAX_PIXELS", 10),
            self.assertRaises(ToolError) as caught,
        ):
            self._read("b.png", "image/png", png)
        self.assertIn("too large", caught.exception.reason)

    def test_an_svg_that_cannot_be_drawn_is_a_failure_of_the_call_alone(self):
        with self.assertRaises(ToolError) as caught:
            self._read("plan.svg", "image/svg+xml", b"<svg><text>kitchen</sv>")

        self.assertIn("unsupported file type", caught.exception.reason)

    def _read_uuid(self, file_uuid):
        return FilesToolProvider().read_file(
            tool_context(user=self.user), ReadFileParams(uuid=file_uuid)
        )

    def test_an_unknown_file_is_a_failure(self):
        import uuid

        with self.assertRaises(ToolError) as caught:
            self._read_uuid(uuid.uuid4())
        self.assertEqual(caught.exception.reason, "File not found or access denied.")
        self.assertFalse(caught.exception.retryable)

    def test_someone_elses_file_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        theirs = File.objects.create(
            owner=stranger, name="diary.txt", node_type=File.NodeType.FILE
        )
        with self.assertRaises(ToolError) as caught:
            self._read_uuid(theirs.uuid)
        self.assertEqual(caught.exception.reason, "File not found or access denied.")

    def test_a_folder_is_a_failure(self):
        folder = File.objects.create(
            owner=self.user, name="Docs", node_type=File.NodeType.FOLDER
        )
        with self.assertRaises(ToolError) as caught:
            self._read_uuid(folder.uuid)
        self.assertEqual(caught.exception.reason, "This is a folder, not a file.")


class FileToolFixtures:
    """Alice, who the tools act for, Bob, whose files she must not reach,
    and a group they are both in."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.bob.groups.add(self.team)

    def tearDown(self):
        cache.clear()

    def call(self, name, arguments=None, **deps):
        deps.setdefault("user", self.alice)
        return run_tool(name, arguments, **deps)

    def payload(self, name, arguments=None, **deps):
        return json.loads(self.call(name, arguments, **deps))

    def refusal(self, name, arguments=None, **deps):
        """The reason the model reads when the call is refused."""
        with self.assertRaises(ToolError) as raised:
            self.call(name, arguments, **deps)
        return raised.exception.reason

    def folder(self, name, owner=None, parent=None, group=None):
        owner = owner or self.alice
        return tree.create_folder(
            owner, name, parent=parent, group=group, acting_user=owner
        )

    def file(self, name, text="", owner=None, parent=None, group=None):
        owner = owner or self.alice
        return tree.create_file(
            owner,
            name,
            parent=parent,
            content=ContentFile(text.encode(), name=name),
            group=group,
            acting_user=owner,
        )

    def text_of(self, node):
        node.refresh_from_db()
        with node.content.open("rb") as handle:
            return handle.read().decode()


class ListFolderTests(FileToolFixtures, TestCase):
    def test_the_top_level_shows_own_files_group_folders_and_shares(self):
        docs = self.folder("Docs")
        self.file("todo.md", "- buy milk\n")
        team_root = self.folder("Team files", owner=self.bob, group=self.team)
        shared = self.file("budget.csv", "a,b\n", owner=self.bob)
        FileShare.objects.create(
            file=shared, shared_by=self.bob, shared_with=self.alice
        )
        self.file("private.md", owner=self.bob)

        listing = self.payload("list_folder")

        self.assertEqual(
            [(i["name"], i["node_type"]) for i in listing["items"]],
            [("Docs", "folder"), ("todo.md", "file")],
        )
        self.assertEqual(listing["items"][0]["uuid"], str(docs.uuid))
        self.assertEqual(listing["items"][1]["size"], 11)
        self.assertEqual(
            [i["uuid"] for i in listing["group_folders"]], [str(team_root.uuid)]
        )
        self.assertEqual(
            [i["uuid"] for i in listing["shared_with_me"]], [str(shared.uuid)]
        )

    def test_a_folder_lists_what_it_holds_and_not_what_was_trashed(self):
        docs = self.folder("Docs")
        self.folder("Drafts", parent=docs)
        self.file("a.md", "x", parent=docs)
        gone = self.file("gone.md", parent=docs)
        trash_item(self.alice, gone)

        listing = self.payload("list_folder", {"folder": str(docs.uuid)})

        self.assertEqual(listing["folder"], "Docs")
        self.assertEqual(listing["path"], "Docs")
        self.assertEqual(listing["total"], 2)
        self.assertEqual([i["name"] for i in listing["items"]], ["Drafts", "a.md"])

    def test_a_shortcut_is_left_out_of_a_listing(self):
        # A shortcut is no file to read and no folder to list: what it opens
        # is found under its own name.
        docs = self.folder("Docs")
        report = self.file("report.md", "x")
        create_shortcut(self.alice, report, docs, name="report link")
        create_shortcut(self.alice, report, None, name="top link")

        inside = self.payload("list_folder", {"folder": str(docs.uuid)})
        top = self.payload("list_folder")

        self.assertEqual(inside["items"], [])
        self.assertEqual([i["name"] for i in top["items"]], ["Docs", "report.md"])

    def test_a_group_folder_lists_what_another_member_put_there(self):
        root = self.folder("Team files", owner=self.bob, group=self.team)
        self.file("plan.md", owner=self.bob, parent=root)

        listing = self.payload("list_folder", {"folder": str(root.uuid)})

        self.assertEqual([i["name"] for i in listing["items"]], ["plan.md"])

    def test_a_long_folder_is_cut_and_says_how_much_it_holds(self):
        docs = self.folder("Docs")
        for index in range(5):
            self.file(f"n{index}.md", parent=docs)

        with patch("workspace.files.ai_tools.LIST_LIMIT", 3):
            listing = self.payload("list_folder", {"folder": str(docs.uuid)})

        self.assertEqual(len(listing["items"]), 3)
        self.assertEqual(listing["total"], 5)

    def test_someone_elses_folder_answers_like_one_that_does_not_exist(self):
        private = self.folder("Bob private", owner=self.bob)
        self.file("secret.md", owner=self.bob, parent=private)

        hidden = self.refusal("list_folder", {"folder": str(private.uuid)})
        absent = self.refusal("list_folder", {"folder": str(uuid4())})

        self.assertEqual(hidden, absent)

    def test_a_folder_of_a_group_the_user_left_is_out_of_reach(self):
        root = self.folder("Team files", owner=self.alice, group=self.team)
        self.alice.groups.remove(self.team)

        self.assertEqual(
            self.refusal("list_folder", {"folder": str(root.uuid)}),
            self.refusal("list_folder", {"folder": str(uuid4())}),
        )

    def test_a_file_is_no_folder_to_list(self):
        note = self.file("a.md")

        self.assertEqual(
            self.refusal("list_folder", {"folder": str(note.uuid)}),
            self.refusal("list_folder", {"folder": str(uuid4())}),
        )


class FindFilesFilterTests(FileToolFixtures, TestCase):
    def find(self, **arguments):
        result = self.call("find_files", arguments)
        if result == "No file matches.":
            return []
        return [item["name"] for item in json.loads(result)["items"]]

    def test_kind_keeps_files_or_folders(self):
        self.folder("budget 2026")
        self.file("budget.csv")

        self.assertEqual(self.find(name="budget", kind="folder"), ["budget 2026"])
        self.assertEqual(self.find(name="budget", kind="file"), ["budget.csv"])

    def test_a_folder_narrows_to_what_it_holds_at_any_depth(self):
        reports = self.folder("Reports")
        deep = self.folder("2026", parent=reports)
        self.file("q1.md", parent=deep)
        self.file("elsewhere.md")

        self.assertEqual(
            self.find(folder=str(reports.uuid), sort="name"), ["2026", "q1.md"]
        )

    def test_a_folder_of_the_same_path_in_another_tree_stays_out(self):
        # Paths repeat across owners: Bob's Reports is not Alice's.
        mine = self.folder("Reports")
        self.file("mine.md", parent=mine)
        his = self.folder("Reports", owner=self.bob)
        shared = self.file("his.md", owner=self.bob, parent=his)
        FileShare.objects.create(
            file=shared, shared_by=self.bob, shared_with=self.alice
        )

        self.assertEqual(self.find(folder=str(mine.uuid)), ["mine.md"])

    def test_someone_elses_folder_answers_like_one_that_does_not_exist(self):
        private = self.folder("Bob private", owner=self.bob)

        self.assertEqual(
            self.refusal("find_files", {"folder": str(private.uuid)}),
            self.refusal("find_files", {"folder": str(uuid4())}),
        )

    def test_a_size_range_only_matches_files(self):
        self.folder("big things")
        self.file("small.md", "x")
        self.file("big.md", "x" * 5000)

        self.assertEqual(self.find(min_size=1000), ["big.md"])
        self.assertEqual(self.find(max_size=10), ["small.md"])

    def test_largest_first_ranks_an_empty_file_last(self):
        self.file("small.md", "x")
        self.file("big.md", "x" * 5000)
        File.objects.create(
            owner=self.alice, name="empty.md", node_type=File.NodeType.FILE
        )

        self.assertEqual(self.find(sort="largest"), ["big.md", "small.md", "empty.md"])
        self.assertEqual(self.find(sort="smallest"), ["empty.md", "small.md", "big.md"])

    def test_the_total_counts_what_the_limit_left_out(self):
        for index in range(4):
            self.file(f"n{index}.md")

        found = self.payload("find_files", {"limit": 2, "sort": "name"})

        self.assertEqual([i["name"] for i in found["items"]], ["n0.md", "n1.md"])
        self.assertEqual(found["total"], 4)

    def test_a_match_names_the_folder_it_can_be_listed_from(self):
        docs = self.folder("Docs")
        self.file("a.md", parent=docs)

        [hit] = self.payload("find_files", {"name": "a.md"})["items"]

        self.assertEqual(hit["parent_folder"], "Docs")
        self.assertEqual(hit["parent_uuid"], str(docs.uuid))


class FindFilesDayBoundaryTests(FileToolFixtures, TestCase):
    """A day asked for is the user's day, not the server's."""

    def changed_at(self, name, moment):
        node = File.objects.create(
            owner=self.alice, name=name, node_type=File.NodeType.FILE
        )
        File.objects.filter(pk=node.pk).update(updated_at=moment)

    def find(self, **arguments):
        result = self.call("find_files", arguments)
        if result == "No file matches.":
            return []
        return [item["name"] for item in json.loads(result)["items"]]

    def test_east_of_utc_the_evening_before_is_already_the_day(self):
        set_setting(self.alice, "core", "timezone", "Asia/Tokyo")
        # 16:00 UTC on the 9th is 01:00 on the 10th in Tokyo.
        self.changed_at("late.md", datetime(2026, 3, 9, 16, 0, tzinfo=UTC))

        self.assertEqual(self.find(modified_after="2026-03-10"), ["late.md"])
        self.assertEqual(self.find(modified_before="2026-03-09"), [])

    def test_west_of_utc_the_small_hours_still_belong_to_the_day_before(self):
        set_setting(self.alice, "core", "timezone", "America/Los_Angeles")
        # 03:00 UTC on the 10th is 20:00 on the 9th in Los Angeles.
        self.changed_at("evening.md", datetime(2026, 3, 10, 3, 0, tzinfo=UTC))

        self.assertEqual(self.find(modified_before="2026-03-09"), ["evening.md"])
        self.assertEqual(self.find(modified_after="2026-03-10"), [])

    def test_a_day_out_of_range_is_refused_before_it_reaches_the_database(self):
        for day in ("9999-12-31", "0001-01-01"):
            with self.subTest(day=day), self.assertRaises(ValidationError):
                self.call("find_files", {"modified_after": day})
            with self.subTest(day=day), self.assertRaises(ValidationError):
                self.call("find_files", {"modified_before": day})

    def test_both_days_are_included(self):
        set_setting(self.alice, "core", "timezone", "Europe/Paris")
        self.changed_at("first.md", datetime(2026, 3, 9, 23, 30, tzinfo=UTC))
        self.changed_at("last.md", datetime(2026, 3, 11, 22, 30, tzinfo=UTC))
        self.changed_at("after.md", datetime(2026, 3, 11, 23, 30, tzinfo=UTC))

        self.assertEqual(
            self.find(
                modified_after="2026-03-10", modified_before="2026-03-11", sort="name"
            ),
            ["first.md", "last.md"],
        )


class CreateFileTests(FileToolFixtures, TestCase):
    def test_a_text_file_lands_at_the_top_level_with_its_text(self):
        created = self.payload(
            "create_file", {"name": "plan.md", "content": "# Plan\n- étape 1\n"}
        )

        node = File.objects.get(pk=created["uuid"])
        self.assertEqual(
            (node.owner, node.parent, node.group), (self.alice, None, None)
        )
        self.assertEqual(node.type, "markdown")
        self.assertEqual(self.text_of(node), "# Plan\n- étape 1\n")
        self.assertEqual(created["size"], len("# Plan\n- étape 1\n".encode()))

    def test_it_lands_in_the_folder_given_and_takes_its_group(self):
        root = self.folder("Team files", owner=self.bob, group=self.team)

        created = self.payload(
            "create_file", {"name": "notes.txt", "folder": str(root.uuid)}
        )

        node = File.objects.get(pk=created["uuid"])
        self.assertEqual(
            (node.parent, node.group, node.owner), (root, self.team, self.alice)
        )

    def test_a_name_already_taken_is_refused_and_nothing_is_written(self):
        existing = self.file("plan.md", "kept")

        reason = self.refusal("create_file", {"name": "plan.md", "content": "new"})

        self.assertIn("already holds an item with this name", reason)
        self.assertEqual(self.text_of(existing), "kept")
        self.assertEqual(File.objects.filter(name="plan.md").count(), 1)

    def test_only_text_can_be_written(self):
        for name in ("report.pdf", "photo.jpg", "sheet.xlsx"):
            with self.subTest(name=name):
                self.assertIn(
                    "not a text file",
                    self.refusal("create_file", {"name": name, "content": "x"}),
                )
        self.assertFalse(File.objects.exists())

    def test_typescript_is_text_though_an_mpeg_stream_shares_its_extension(self):
        created = self.payload(
            "create_file", {"name": "app.ts", "content": "export const x = 1;\n"}
        )

        self.assertEqual(File.objects.get(pk=created["uuid"]).type, "typescript")

    def test_a_name_without_a_known_extension_is_taken_for_text(self):
        created = self.payload("create_file", {"name": "Makefile", "content": "all:\n"})
        self.assertEqual(self.text_of(File.objects.get(pk=created["uuid"])), "all:\n")

    def test_a_name_that_is_a_path_is_refused(self):
        self.assertIn("'/'", self.refusal("create_file", {"name": "a/b.md"}))
        self.assertIn("required", self.refusal("create_file", {"name": "  "}))

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        private = self.folder("Bob private", owner=self.bob)

        hidden = self.refusal(
            "create_file", {"name": "a.md", "folder": str(private.uuid)}
        )
        absent = self.refusal("create_file", {"name": "a.md", "folder": str(uuid4())})

        self.assertEqual(hidden, absent)
        self.assertFalse(File.objects.filter(name="a.md").exists())

    def test_a_trashed_folder_takes_nothing(self):
        docs = self.folder("Docs")
        trash_item(self.alice, docs)

        self.assertEqual(
            self.refusal("create_file", {"name": "a.md", "folder": str(docs.uuid)}),
            self.refusal("create_file", {"name": "a.md", "folder": str(uuid4())}),
        )

    def test_the_text_is_bounded(self):
        with self.assertRaises(ValidationError):
            self.call("create_file", {"name": "a.md", "content": "x" * 100_001})


class CreateFolderTests(FileToolFixtures, TestCase):
    def test_a_folder_is_created_where_asked(self):
        docs = self.folder("Docs")

        created = self.payload(
            "create_folder", {"name": "2026", "folder": str(docs.uuid)}
        )

        node = File.objects.get(pk=created["uuid"])
        self.assertEqual(
            (node.node_type, node.parent, node.owner), ("folder", docs, self.alice)
        )

    def test_a_name_already_taken_is_refused(self):
        self.folder("Docs")
        self.assertIn(
            "already holds an item with this name",
            self.refusal("create_folder", {"name": "Docs"}),
        )

    def test_a_folder_out_of_reach_answers_like_one_that_does_not_exist(self):
        private = self.folder("Bob private", owner=self.bob)

        self.assertEqual(
            self.refusal("create_folder", {"name": "x", "folder": str(private.uuid)}),
            self.refusal("create_folder", {"name": "x", "folder": str(uuid4())}),
        )
        self.assertFalse(File.objects.filter(name="x").exists())


class UpdateFileTests(FileToolFixtures, TestCase):
    CONVERSATION = "11111111-1111-1111-1111-111111111111"

    def version_read(self, node, **deps):
        """The version read_file gives for *node*, None when it gives none."""
        shown = self.call("read_file", {"uuid": str(node.uuid)}, **deps)
        for line in shown.split("\n\n", 1)[0].splitlines():
            if line.startswith("Version: "):
                return line.removeprefix("Version: ")
        return None

    def ask(self, node, text, option_index=APPROVING_OPTION, **deps):
        """The first call, its question then answered with *option_index*."""
        context = {}
        returned = self.call(
            "update_file",
            {
                "file": str(node.uuid),
                "content": text,
                "version": self.version_read(node, **deps),
            },
            context=context,
            conversation_id=self.CONVERSATION,
            **deps,
        )
        asked = json.loads(asked_text(returned))
        if option_index is not None:
            answer(context, deps.get("user", self.alice), option_index)
        return asked, context

    def confirm(self, token, **deps):
        deps.setdefault("conversation_id", self.CONVERSATION)
        return self.call("update_file", {"confirmation_token": token}, **deps)

    def test_the_first_call_writes_nothing_and_asks_the_user(self):
        note = self.file("plan.md", "old")

        answer, context = self.ask(note, "new")

        self.assertEqual(answer["status"], "awaiting confirmation")
        self.assertEqual(self.text_of(note), "old")
        self.assertIn('"plan.md"', context["question"]["question"])
        self.assertTrue(context["stop_after_round"])

    def test_the_confirmed_call_writes_what_the_user_was_asked_about(self):
        note = self.file("plan.md", "old")
        answer, _ = self.ask(note, "new text")

        done = json.loads(self.confirm(answer["confirmation_token"]))

        self.assertEqual(done["uuid"], str(note.uuid))
        self.assertEqual(self.text_of(note), "new text")

    def test_the_confirming_call_cannot_change_the_file_or_the_text(self):
        note = self.file("plan.md", "old")
        other = self.file("other.md", "untouched")
        answer, _ = self.ask(note, "agreed")

        self.call(
            "update_file",
            {
                "confirmation_token": answer["confirmation_token"],
                "file": str(other.uuid),
                "content": "swapped",
            },
            conversation_id=self.CONVERSATION,
        )

        self.assertEqual(self.text_of(note), "agreed")
        self.assertEqual(self.text_of(other), "untouched")

    def test_a_token_redeems_nothing_unless_the_user_said_yes(self):
        note = self.file("plan.md", "old")
        declined, _ = self.ask(note, "after no", option_index=1)
        ignored, _ = self.ask(note, "after nothing", option_index=None)

        for asked in (declined, ignored):
            with self.assertRaises(ToolError) as raised:
                self.confirm(asked["confirmation_token"])
            self.assertIn("did not pick the option", raised.exception.reason)
        self.assertEqual(self.text_of(note), "old")

    def test_a_token_is_spent_once(self):
        note = self.file("plan.md", "old")
        answer, _ = self.ask(note, "new")
        self.confirm(answer["confirmation_token"])

        with self.assertRaises(ToolError):
            self.confirm(answer["confirmation_token"])

    def test_a_token_is_no_use_to_someone_else_or_somewhere_else(self):
        note = self.file("plan.md", "old")
        answer, _ = self.ask(note, "new")
        token = answer["confirmation_token"]

        with self.assertRaises(ToolError):
            self.confirm(token, user=self.bob)
        with self.assertRaises(ToolError):
            self.confirm(token, conversation_id="22222222-2222-2222-2222-222222222222")
        self.assertEqual(self.text_of(note), "old")

    def test_a_file_that_changed_since_the_question_is_left_alone(self):
        note = self.file("plan.md", "old")
        answer, _ = self.ask(note, "from the assistant")
        update_content(
            File.objects.get(pk=note.pk),
            ContentFile(b"typed by the user meanwhile", name="plan.md"),
            acting_user=self.alice,
        )

        with self.assertRaises(ToolError) as raised:
            self.confirm(answer["confirmation_token"])

        self.assertIn("changed in the meantime", raised.exception.reason)
        self.assertEqual(self.text_of(note), "typed by the user meanwhile")

    def test_access_withdrawn_since_the_question_stops_the_write(self):
        note = self.file("shared.md", "bob's", owner=self.bob)
        share = FileShare.objects.create(
            file=note, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )
        answer, _ = self.ask(note, "alice's")
        share.delete()

        with self.assertRaises(ToolError):
            self.confirm(answer["confirmation_token"])

        self.assertEqual(self.text_of(note), "bob's")

    def test_a_read_write_share_may_rewrite_and_a_read_only_one_may_not(self):
        note = self.file("shared.md", "bob's", owner=self.bob)
        share = FileShare.objects.create(
            file=note, shared_by=self.bob, shared_with=self.alice, permission="ro"
        )

        reason = self.refusal(
            "update_file",
            {
                "file": str(note.uuid),
                "content": "x",
                "version": self.version_read(note),
            },
        )
        self.assertIn("cannot replace", reason)

        share.permission = "rw"
        share.save(update_fields=["permission"])
        answer, _ = self.ask(note, "alice's")
        self.confirm(answer["confirmation_token"])
        self.assertEqual(self.text_of(note), "alice's")

    def test_a_file_out_of_reach_answers_like_one_that_does_not_exist(self):
        secret = self.file("secret.md", "bob's", owner=self.bob)

        hidden = self.refusal("update_file", {"file": str(secret.uuid), "content": "x"})
        absent = self.refusal("update_file", {"file": str(uuid4()), "content": "x"})

        self.assertEqual(hidden, absent)

    def test_a_file_someone_else_locked_is_refused_before_asking(self):
        root = self.folder("Team files", owner=self.bob, group=self.team)
        note = self.file("plan.md", "old", owner=self.bob, parent=root)
        File.objects.filter(pk=note.pk).update(
            locked_by=self.bob,
            locked_at=timezone.now(),
            lock_expires_at=timezone.now() + timedelta(minutes=5),
        )
        context = {}

        with self.assertRaises(ToolError) as raised:
            self.call(
                "update_file",
                {
                    "file": str(note.uuid),
                    "content": "new",
                    "version": self.version_read(note),
                },
                context=context,
            )

        self.assertIn("locked", raised.exception.reason)
        self.assertNotIn("question", context)

    def test_a_folder_is_not_a_file_to_rewrite(self):
        docs = self.folder("Docs")

        self.assertIn(
            "not a file",
            self.refusal("update_file", {"file": str(docs.uuid), "content": "x"}),
        )

    def refused_before_asking(self, node, version):
        context = {}
        with self.assertRaises(ToolError) as raised:
            self.call(
                "update_file",
                {"file": str(node.uuid), "content": "new", "version": version},
                context=context,
            )
        self.assertNotIn("question", context)
        return raised.exception.reason

    def test_a_rewrite_quotes_the_version_that_was_read(self):
        note = self.file("plan.md", "old")
        version = self.version_read(note)

        self.assertEqual(version, File.objects.get(pk=note.pk).content_hash)
        for missing in ("", "not-the-version"):
            with self.subTest(version=missing):
                self.assertIn(
                    "not the version", self.refused_before_asking(note, missing)
                )
        self.assertEqual(self.text_of(note), "old")

    def test_a_file_saved_since_it_was_read_is_not_asked_about(self):
        # The new text was written from a version the file is no longer in:
        # the hash pinned with the question would be the newer one's, and
        # the rewrite would take with it what the assistant never saw.
        note = self.file("plan.md", "read by the assistant")
        version = self.version_read(note)
        update_content(
            File.objects.get(pk=note.pk),
            ContentFile(b"saved by the user since", name="plan.md"),
            acting_user=self.alice,
        )

        self.assertIn("not the version", self.refused_before_asking(note, version))
        self.assertEqual(self.text_of(note), "saved by the user since")

    def test_a_file_too_long_to_be_read_whole_is_not_rewritten(self):
        long = self.file("journal.md", "line of the journal\n" * 2000)
        shown = self.call("read_file", {"uuid": str(long.uuid)})

        self.assertIn("Truncated:", shown)
        self.assertIsNone(self.version_read(long))
        current = File.objects.get(pk=long.pk).content_hash
        self.assertIn("cannot be rewritten", self.refused_before_asking(long, current))

    def test_text_past_a_long_blank_stretch_is_not_lost_to_a_rewrite(self):
        # The read stops inside the blank stretch and shows "A" alone, and so
        # does the beginning of the stored bytes once trimmed.
        spaced = self.file("spaced.txt", "A" + " " * 140_000 + "B")
        current = File.objects.get(pk=spaced.pk).content_hash

        self.assertIsNone(self.version_read(spaced))
        self.assertIn(
            "cannot be rewritten", self.refused_before_asking(spaced, current)
        )
        self.assertTrue(self.text_of(spaced).endswith("B"))

    def test_a_file_read_without_its_markup_is_not_rewritten(self):
        page = self.file("page.html", "<html><body><h1>Title</h1></body></html>\n")

        self.assertIsNone(self.version_read(page))
        current = File.objects.get(pk=page.pk).content_hash
        self.assertIn("cannot be rewritten", self.refused_before_asking(page, current))
        self.assertIn("<h1>", self.text_of(page))

    def test_bytes_filed_under_no_type_are_not_taken_for_text(self):
        # What a client that names no type leaves behind: no extension to go
        # by, and a category that says nothing of the bytes.
        blob = self.file("firmware", "placeholder")
        blob.content.save("firmware", ContentFile(bytes(range(256)) * 8), save=False)
        File.objects.filter(pk=blob.pk).update(
            type="unknown",
            category="unknown",
            mime_type="application/octet-stream",
            size=2048,
            content=blob.content.name,
        )
        current = File.objects.get(pk=blob.pk).content_hash

        self.assertIn("cannot be rewritten", self.refused_before_asking(blob, current))

    def test_text_that_is_not_utf8_is_not_rewritten(self):
        legacy = self.file("legacy.txt", "placeholder")
        legacy.content.save(
            "legacy.txt", ContentFile("café crème\n".encode("latin-1")), save=False
        )
        File.objects.filter(pk=legacy.pk).update(size=11, content=legacy.content.name)
        current = File.objects.get(pk=legacy.pk).content_hash

        self.assertIn(
            "cannot be rewritten", self.refused_before_asking(legacy, current)
        )

    def test_a_picture_is_not_rewritten(self):
        picture = File.objects.create(
            owner=self.alice,
            name="photo.png",
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            type="png",
            category="image",
        )

        self.assertIn(
            "cannot be rewritten", self.refused_before_asking(picture, "empty")
        )

    def test_an_empty_file_can_be_filled(self):
        created = self.payload("create_file", {"name": "notes.md"})
        note = File.objects.get(pk=created["uuid"])

        answer, _ = self.ask(note, "first line\n")
        self.confirm(answer["confirmation_token"])

        self.assertEqual(self.text_of(note), "first line\n")

    def test_a_write_that_failed_is_reported_as_nothing_written(self):
        note = self.file("plan.md", "old")
        answer, _ = self.ask(note, "new")

        with (
            patch(
                "workspace.files.services.content_writes.clear_failures",
                side_effect=DatabaseError("the failure ledger is unreachable"),
            ),
            self.assertLogs("workspace.files.ai_tools", level="ERROR"),
            self.assertRaises(ToolError) as raised,
        ):
            self.confirm(answer["confirmation_token"])

        self.assertIn("Nothing was written", raised.exception.reason)
        self.assertEqual(self.text_of(note), "old")


class ReadFileForARewriteTests(FileToolFixtures, TestCase):
    """What a read says of the text it shows, for whoever rewrites from it."""

    def test_a_text_file_shown_whole_comes_with_its_version(self):
        note = self.file("plan.md", "# Plan\n- one\n")

        shown = self.call("read_file", {"uuid": str(note.uuid)})

        self.assertIn(f"Version: {File.objects.get(pk=note.pk).content_hash}", shown)
        self.assertNotIn("Truncated:", shown)
        self.assertTrue(shown.endswith("# Plan\n- one"))

    def test_an_emoji_does_not_keep_a_note_from_being_rewritten(self):
        note = self.file("party.md", "Party 🎉 on Friday")

        shown = self.call("read_file", {"uuid": str(note.uuid)})

        self.assertIn("Version: ", shown)
        self.assertTrue(shown.endswith("Party 🎉 on Friday"))

    def test_a_document_has_no_version(self):
        from workspace.common.documents import extraction
        from workspace.common.tests.office_fixtures import make_docx

        payload = make_docx(["the treasurer resigned"])
        document = File.objects.create(
            owner=self.alice,
            name="minutes.docx",
            node_type=File.NodeType.FILE,
            mime_type=extraction.DOCX,
            type="docx",
            category="document",
            size=len(payload),
            content=ContentFile(payload, name="minutes.docx"),
        )

        shown = self.call("read_file", {"uuid": str(document.uuid)})

        self.assertIn("treasurer", shown)
        self.assertNotIn("Version:", shown)


class MoveFilesTests(FileToolFixtures, TestCase):
    def test_files_move_into_a_folder_with_their_content(self):
        docs = self.folder("Docs")
        one = self.file("one.md", "1")
        two = self.file("two.md", "2")

        report = self.payload(
            "move_files",
            {"files": [str(one.uuid), str(two.uuid)], "destination": str(docs.uuid)},
        )

        self.assertEqual((report["done"], report["failed"]), (2, 0))
        one.refresh_from_db()
        self.assertEqual((one.parent, one.path), (docs, "Docs/one.md"))
        self.assertEqual(self.text_of(one), "1")
        self.assertEqual(self.text_of(two), "2")

    def test_no_destination_is_the_top_level(self):
        docs = self.folder("Docs")
        note = self.file("a.md", parent=docs)

        self.payload("move_files", {"files": [str(note.uuid)]})

        note.refresh_from_db()
        self.assertIsNone(note.parent)

    def test_a_folder_moved_before_its_child_does_not_strand_it(self):
        # The child is read again at its turn: its folder has just moved.
        docs = self.folder("Docs")
        target = self.folder("Archive")
        child = self.file("a.md", "kept", parent=docs)

        report = self.payload(
            "move_files",
            {
                "files": [str(docs.uuid), str(child.uuid)],
                "destination": str(target.uuid),
            },
        )

        self.assertEqual(report["done"], 2)
        child.refresh_from_db()
        self.assertEqual(child.path, "Archive/a.md")
        self.assertEqual(self.text_of(child), "kept")

    def test_a_file_out_of_reach_and_one_that_does_not_exist_read_the_same(self):
        docs = self.folder("Docs")
        secret = self.file("secret.md", owner=self.bob)
        mine = self.file("mine.md")
        missing = uuid4()

        report = self.payload(
            "move_files",
            {
                "files": [str(secret.uuid), str(missing), str(mine.uuid)],
                "destination": str(docs.uuid),
            },
        )

        hidden, absent, moved = report["items"]
        self.assertEqual(
            {k: v for k, v in hidden.items() if k != "uuid"},
            {k: v for k, v in absent.items() if k != "uuid"},
        )
        self.assertEqual(moved["result"], "moved")
        self.assertEqual((report["done"], report["failed"]), (1, 2))
        secret.refresh_from_db()
        self.assertIsNone(secret.parent)

    def test_a_destination_out_of_reach_answers_like_one_that_does_not_exist(self):
        private = self.folder("Bob private", owner=self.bob)
        note = self.file("a.md")

        hidden = self.refusal(
            "move_files", {"files": [str(note.uuid)], "destination": str(private.uuid)}
        )
        absent = self.refusal(
            "move_files", {"files": [str(note.uuid)], "destination": str(uuid4())}
        )

        self.assertEqual(hidden, absent)
        note.refresh_from_db()
        self.assertIsNone(note.parent)

    def test_a_name_taken_in_the_destination_leaves_the_file_where_it_was(self):
        docs = self.folder("Docs")
        self.file("a.md", "there", parent=docs)
        coming = self.file("a.md", "coming")

        report = self.payload(
            "move_files", {"files": [str(coming.uuid)], "destination": str(docs.uuid)}
        )

        self.assertIn("already holds", report["items"][0]["error"])
        coming.refresh_from_db()
        self.assertIsNone(coming.parent)

    def test_the_root_folder_of_a_group_stays_where_it_is(self):
        root = self.folder("Team files", owner=self.alice, group=self.team)
        docs = self.folder("Docs")

        report = self.payload(
            "move_files", {"files": [str(root.uuid)], "destination": str(docs.uuid)}
        )

        self.assertEqual(report["done"], 0)
        root.refresh_from_db()
        self.assertIsNone(root.parent)

    def test_a_folder_cannot_go_inside_itself(self):
        docs = self.folder("Docs")
        inner = self.folder("Inner", parent=docs)

        report = self.payload(
            "move_files", {"files": [str(docs.uuid)], "destination": str(inner.uuid)}
        )

        self.assertIn("inside itself", report["items"][0]["error"])

    def test_a_file_shared_read_write_is_not_the_recipients_to_move(self):
        note = self.file("shared.md", owner=self.bob)
        FileShare.objects.create(
            file=note, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )
        docs = self.folder("Docs")

        report = self.payload(
            "move_files", {"files": [str(note.uuid)], "destination": str(docs.uuid)}
        )

        self.assertEqual(report["done"], 0)
        note.refresh_from_db()
        self.assertEqual((note.parent, note.owner), (None, self.bob))

    def test_more_than_the_limit_is_refused_whole(self):
        with self.assertRaises(ValidationError):
            self.call("move_files", {"files": [str(uuid4()) for _ in range(51)]})


class RenameFilesTests(FileToolFixtures, TestCase):
    def test_each_item_takes_its_new_name_and_stays_in_its_folder(self):
        docs = self.folder("Docs")
        one = self.file("draft-1.txt", "1", parent=docs)
        two = self.file("draft-2.txt", "2", parent=docs)

        report = self.payload(
            "rename_files",
            {
                "renames": [
                    {"file": str(one.uuid), "name": "final-1.md"},
                    {"file": str(two.uuid), "name": "final-2.md"},
                ]
            },
        )

        self.assertEqual(report["done"], 2)
        self.assertEqual(
            [i["name"] for i in report["items"]], ["final-1.md", "final-2.md"]
        )
        one.refresh_from_db()
        self.assertEqual(
            (one.name, one.parent, one.path), ("final-1.md", docs, "Docs/final-1.md")
        )
        self.assertEqual(self.text_of(one), "1")

    def test_a_name_taken_or_unusable_fails_that_item_only(self):
        self.file("taken.md")
        first = self.file("a.md")
        second = self.file("b.md")
        third = self.file("c.md")

        report = self.payload(
            "rename_files",
            {
                "renames": [
                    {"file": str(first.uuid), "name": "taken.md"},
                    {"file": str(second.uuid), "name": "x/y.md"},
                    {"file": str(third.uuid), "name": "fine.md"},
                ]
            },
        )

        self.assertEqual((report["done"], report["failed"]), (1, 2))
        self.assertIn("already holds", report["items"][0]["error"])
        self.assertIn("'/'", report["items"][1]["error"])
        first.refresh_from_db()
        self.assertEqual(first.name, "a.md")

    def test_a_file_out_of_reach_and_one_that_does_not_exist_read_the_same(self):
        secret = self.file("secret.md", owner=self.bob)

        report = self.payload(
            "rename_files",
            {
                "renames": [
                    {"file": str(secret.uuid), "name": "mine-now.md"},
                    {"file": str(uuid4()), "name": "mine-now.md"},
                ]
            },
        )

        hidden, absent = report["items"]
        self.assertEqual(
            {k: v for k, v in hidden.items() if k != "uuid"},
            {k: v for k, v in absent.items() if k != "uuid"},
        )
        secret.refresh_from_db()
        self.assertEqual(secret.name, "secret.md")


class CopyFilesTests(FileToolFixtures, TestCase):
    def test_a_copy_is_a_file_of_its_own(self):
        docs = self.folder("Docs")
        source = self.file("a.md", "original")

        report = self.payload(
            "copy_files", {"files": [str(source.uuid)], "destination": str(docs.uuid)}
        )

        [item] = report["items"]
        copy = File.objects.get(pk=item["copy_uuid"])
        self.assertEqual(
            (copy.parent, copy.name, copy.owner), (docs, "a.md", self.alice)
        )
        self.assertNotEqual(copy.content.name, source.content.name)
        self.assertEqual(self.text_of(copy), "original")

    def test_a_name_taken_gives_the_copy_a_free_one_and_says_which(self):
        source = self.file("a.md", "original")

        report = self.payload("copy_files", {"files": [str(source.uuid)]})

        [item] = report["items"]
        self.assertNotEqual(item["copy_name"], "a.md")
        self.assertTrue(File.objects.filter(pk=item["copy_uuid"]).exists())

    def test_a_file_shared_with_the_user_is_not_theirs_to_copy(self):
        # The registry keeps a copy for whoever may edit the file: a share
        # hands over the reading, and a shortcut is how it is kept at hand.
        shared = self.file("budget.csv", "a,b\n", owner=self.bob)
        FileShare.objects.create(
            file=shared, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )

        report = self.payload("copy_files", {"files": [str(shared.uuid)]})

        self.assertIn("not allowed", report["items"][0]["error"])
        self.assertFalse(File.objects.filter(owner=self.alice).exists())

    def test_a_file_out_of_reach_and_one_that_does_not_exist_read_the_same(self):
        secret = self.file("secret.md", "bob's", owner=self.bob)

        report = self.payload("copy_files", {"files": [str(secret.uuid), str(uuid4())]})

        hidden, absent = report["items"]
        self.assertEqual(
            {k: v for k, v in hidden.items() if k != "uuid"},
            {k: v for k, v in absent.items() if k != "uuid"},
        )
        self.assertFalse(File.objects.filter(owner=self.alice).exists())

    @override_settings(**BLOCKING)
    def test_a_quarantined_file_is_not_copied(self):
        source = self.file("a.md", "original")
        FileScan.objects.create(
            file=source,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

        report = self.payload("copy_files", {"files": [str(source.uuid)]})

        self.assertEqual(report["done"], 0)
        self.assertEqual(File.objects.filter(owner=self.alice).count(), 1)

    @override_settings(**BLOCKING)
    def test_a_folder_copy_names_the_files_in_quarantine_it_left_behind(self):
        docs = self.folder("Docs")
        self.file("kept.md", "fine", parent=docs)
        infected = self.file("bad.md", "payload", parent=docs)
        FileScan.objects.create(
            file=infected,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )

        report = self.payload("copy_files", {"files": [str(docs.uuid)]})

        [item] = report["items"]
        self.assertEqual(item["result"], "copied without its files in quarantine")
        self.assertEqual(item["left_out"], ["bad.md"])
        copy = File.objects.get(pk=item["copy_uuid"])
        self.assertEqual(
            list(File.objects.filter(parent=copy).values_list("name", flat=True)),
            ["kept.md"],
        )


class TrashFilesTests(FileToolFixtures, TestCase):
    def test_a_folder_goes_to_the_trash_with_what_it_holds(self):
        docs = self.folder("Docs")
        inside = self.file("a.md", parent=docs)
        kept = self.file("kept.md")

        report = self.payload("trash_files", {"files": [str(docs.uuid)]})

        self.assertEqual(report["done"], 1)
        for node in (docs, inside):
            node.refresh_from_db()
            self.assertIsNotNone(node.deleted_at)
        kept.refresh_from_db()
        self.assertIsNone(kept.deleted_at)

    def test_a_file_out_of_reach_and_one_that_does_not_exist_read_the_same(self):
        secret = self.file("secret.md", owner=self.bob)

        report = self.payload(
            "trash_files", {"files": [str(secret.uuid), str(uuid4())]}
        )

        hidden, absent = report["items"]
        self.assertEqual(
            {k: v for k, v in hidden.items() if k != "uuid"},
            {k: v for k, v in absent.items() if k != "uuid"},
        )
        secret.refresh_from_db()
        self.assertIsNone(secret.deleted_at)

    def test_an_item_already_in_the_trash_reads_like_one_that_does_not_exist(self):
        note = self.file("a.md")
        trash_item(self.alice, note)

        report = self.payload("trash_files", {"files": [str(note.uuid), str(uuid4())]})

        trashed, absent = report["items"]
        self.assertEqual(
            {k: v for k, v in trashed.items() if k != "uuid"},
            {k: v for k, v in absent.items() if k != "uuid"},
        )

    def test_a_shared_file_is_not_the_recipients_to_trash(self):
        note = self.file("shared.md", owner=self.bob)
        FileShare.objects.create(
            file=note, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )

        report = self.payload("trash_files", {"files": [str(note.uuid)]})

        self.assertEqual(report["done"], 0)
        note.refresh_from_db()
        self.assertIsNone(note.deleted_at)

    def test_the_root_folder_of_a_group_is_not_trashed(self):
        root = self.folder("Team files", owner=self.alice, group=self.team)

        report = self.payload("trash_files", {"files": [str(root.uuid)]})

        self.assertEqual(report["done"], 0)
        root.refresh_from_db()
        self.assertIsNone(root.deleted_at)

    def test_a_group_member_trashes_what_another_member_put_there(self):
        root = self.folder("Team files", owner=self.bob, group=self.team)
        note = self.file("plan.md", owner=self.bob, parent=root)

        report = self.payload("trash_files", {"files": [str(note.uuid)]})

        self.assertEqual(report["done"], 1)

    def test_an_item_named_twice_is_handled_once(self):
        note = self.file("a.md")

        report = self.payload(
            "trash_files", {"files": [str(note.uuid), str(note.uuid)]}
        )

        self.assertEqual((report["done"], len(report["items"])), (1, 1))
