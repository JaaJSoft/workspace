"""A selection named by the listing that holds it (``query``) in place of
``uuids``: the batch, the operations, the archive and the actions a batch may
take all read the same listing the page shows.
"""

import io
import uuid
import zipfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files.models import (
    File,
    FileFavorite,
    FileOperation,
    FileShare,
    FileTag,
    PinnedFolder,
    Tag,
)
from workspace.files.services import trash, tree
from workspace.files.tasks import run_file_operation
from workspace.users.services.settings import set_setting

User = get_user_model()

BATCH = "/api/v1/files/batch"
OPERATIONS = "/api/v1/files/operations"
DOWNLOAD = "/api/v1/files/download"
ACTIONS = "/api/v1/files/batch/available-actions"
UNREACHABLE = "This item does not exist or is out of your reach."


def _run_now(operation_uuid):
    return run_file_operation.apply(args=[operation_uuid])


class QueryFixture(APITestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.sub = tree.create_folder(self.alice, "Sub", self.docs)
        self.report = self.file("report.txt", self.docs)
        self.budget = self.file("budget.txt", self.docs)
        self.hidden = self.file(".secret", self.docs)
        self.elsewhere = self.file("elsewhere.txt")
        self.theirs = tree.create_folder(self.bob, "Theirs")
        self.their_file = self.file("theirs.txt", self.theirs, owner=self.bob)
        self.client.force_authenticate(self.alice)

    def tearDown(self):
        cache.clear()

    def file(self, name, parent=None, owner=None, body=b"x"):
        return tree.create_file(
            owner or self.alice,
            name,
            parent=parent,
            content=ContentFile(body, name=name),
        )

    def in_docs(self, **query):
        return {"folder": str(self.docs.pk), **query}

    def batch(self, action, query, data=None):
        body = {"action": action, "query": query}
        if data is not None:
            body["data"] = data
        return self.client.post(BATCH, body, format="json")

    def operate(self, kind, query, **fields):
        with patch.object(run_file_operation, "delay", side_effect=_run_now):
            return self.client.post(
                OPERATIONS, {"kind": kind, "query": query, **fields}, format="json"
            )

    def actions(self, **body):
        return self.client.post(ACTIONS, body, format="json")

    def favorites(self):
        starred = FileFavorite.objects.filter(owner=self.alice)
        return set(starred.values_list("file_id", flat=True))


class QueriedRowsTests(QueryFixture):
    """What a query lists, read through the batch that stars it."""

    def starred_by(self, query):
        FileFavorite.objects.filter(owner=self.alice).delete()
        response = self.batch("favorite", query)
        self.assertEqual(response.status_code, 204, response.content)
        return self.favorites()

    def test_a_folder_is_what_it_holds_without_its_hidden_nodes(self):
        self.assertEqual(
            self.starred_by(self.in_docs()),
            {self.sub.pk, self.report.pk, self.budget.pk},
        )

    def test_hidden_nodes_are_included_on_demand(self):
        self.assertIn(
            self.hidden.pk, self.starred_by(self.in_docs(include_hidden=True))
        )

    def test_no_view_is_the_callers_root(self):
        self.assertEqual(self.starred_by({}), {self.docs.pk, self.elsewhere.pk})

    def test_the_toolbar_filters_narrow_it(self):
        self.assertEqual(self.starred_by(self.in_docs(q="REP")), {self.report.pk})
        self.assertEqual(
            self.starred_by(self.in_docs(node_type=["folder"])), {self.sub.pk}
        )

    def test_the_excluded_nodes_are_left_out(self):
        query = self.in_docs(exclude=[str(self.report.pk), str(uuid.uuid4())])
        self.assertEqual(self.starred_by(query), {self.sub.pk, self.budget.pk})

    def test_a_tag_lists_what_carries_it(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")
        FileTag.objects.create(file=self.budget, tag=tag)
        FileTag.objects.create(file=self.elsewhere, tag=tag)
        self.assertEqual(
            self.starred_by({"tag": str(tag.pk)}), {self.budget.pk, self.elsewhere.pk}
        )
        self.assertEqual(
            self.starred_by(self.in_docs(with_tag=[str(tag.pk)])), {self.budget.pk}
        )

    def test_the_favorite_filter_keeps_either_half(self):
        FileFavorite.objects.create(owner=self.alice, file=self.report)
        response = self.batch("unfavorite", self.in_docs(favorite=True))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.favorites(), set())

    def test_the_shared_view_lists_what_others_shared(self):
        FileShare.objects.create(
            file=self.their_file, shared_by=self.bob, shared_with=self.alice
        )
        self.assertEqual(self.starred_by({"view": "shared"}), {self.their_file.pk})

    def test_a_long_exclusion_fits_in_one_statement(self):
        excluded = [str(uuid.uuid4()) for _ in range(999)] + [str(self.report.pk)]
        with sqlite_parameter_limit(200):
            starred = self.starred_by(self.in_docs(exclude=excluded))
        self.assertEqual(starred, {self.sub.pk, self.budget.pk})

    def test_the_page_names_the_listing_it_shows(self):
        """What the footer embeds is a query the API reads back to the rows
        the page lists."""
        tag = Tag.objects.create(owner=self.alice, name="Work")
        FileTag.objects.create(file=self.budget, tag=tag)
        self.client.force_login(self.alice)
        cases = {
            f"/files/{self.docs.pk}": {self.sub.pk, self.report.pk, self.budget.pk},
            f"/files/{self.docs.pk}?q=rep&node_type=file": {self.report.pk},
            f"/files/{self.docs.pk}?with_tag={tag.pk}": {self.budget.pk},
            f"/files?tag={tag.pk}": {self.budget.pk},
            "/files": {self.docs.pk, self.elsewhere.pk},
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                page = self.client.get(url)
                query = page.context["listing_query"]
                self.assertEqual(self.starred_by(query), expected)

    def test_the_page_names_the_sort_it_shows(self):
        self.client.force_login(self.alice)
        url = f"/files/{self.docs.pk}"
        sorted_page = self.client.get(f"{url}?ordering=-size")
        self.assertEqual(sorted_page.context["listing_query"]["ordering"], "-size")
        self.assertNotIn("ordering", self.client.get(url).context["listing_query"])

        set_setting(
            self.alice,
            "files",
            "preferences",
            {"defaultSort": "name", "defaultSortDir": "desc"},
        )
        preferred = self.client.get(url)
        self.assertEqual(preferred.context["listing_query"]["ordering"], "-name")

    def test_every_answer_that_renders_the_footer_names_the_listing(self):
        self.client.force_login(self.alice)
        url = f"/files/{self.docs.pk}"
        alpine = {"X-Alpine-Request": "true"}
        answers = (
            self.client.get(url),
            self.client.get(f"{url}?q=rep", headers=alpine),
            self.client.get(f"{url}?nodes={self.report.pk}", headers=alpine),
        )
        for answer in answers:
            self.assertContains(
                answer, '<script id="listing-query-data" type="application/json">'
            )

    def test_the_page_says_whether_it_shows_hidden_nodes(self):
        set_setting(self.alice, "files", "preferences", {"showHiddenFiles": True})
        self.client.force_login(self.alice)
        page = self.client.get(f"/files/{self.docs.pk}")
        query = page.context["listing_query"]
        self.assertIs(query["include_hidden"], True)
        self.assertIn(self.hidden.pk, self.starred_by(query))

    def test_the_trash_is_named_by_its_view(self):
        trash.trash_item(self.alice, self.report)
        self.client.force_login(self.alice)
        page = self.client.get("/files/trash")
        self.assertEqual(
            page.context["listing_query"], {"view": "trash", "include_hidden": False}
        )


class QueryRequestTests(QueryFixture):
    def test_uuids_and_a_query_together_are_refused(self):
        body = {
            "action": "favorite",
            "uuids": [str(self.report.pk)],
            "query": self.in_docs(),
        }
        response = self.client.post(BATCH, body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["query"])
        self.assertEqual(self.favorites(), set())

    def test_neither_is_refused_like_a_body_without_uuids(self):
        response = self.client.post(BATCH, {"action": "favorite"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"uuids": ["This field is required."]})

    def test_a_listing_is_one_view(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")
        response = self.batch(
            "favorite", {"folder": str(self.docs.pk), "tag": str(tag.pk)}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["query"]), ["tag"])

    def test_a_malformed_filter_names_its_field(self):
        for field, value in (
            ("node_type", ["drawer"]),
            ("favorite", "perhaps"),
            ("with_tag", ["nope"]),
            ("view", "everything"),
            ("exclude", ["nope"]),
            ("ordering", "weight"),
        ):
            with self.subTest(field=field):
                response = self.batch("favorite", self.in_docs(**{field: value}))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()["query"]), [field])

    def test_more_than_a_thousand_exclusions_are_refused(self):
        excluded = [str(uuid.uuid4()) for _ in range(1001)]
        response = self.batch("favorite", self.in_docs(exclude=excluded))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["query"]), ["exclude"])


class QueryAccessTests(QueryFixture):
    """A folder or a tag out of reach answers like one that does not exist."""

    def assert_same_refusal(self, send):
        hidden = send(str(self.theirs.pk))
        absent = send(str(uuid.uuid4()))
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(hidden.json(), {"query": {"folder": [UNREACHABLE]}})

    def test_on_the_batch(self):
        self.assert_same_refusal(
            lambda folder: self.batch("favorite", {"folder": folder})
        )
        self.assertEqual(self.favorites(), set())

    def test_on_the_operations(self):
        self.assert_same_refusal(
            lambda folder: self.operate("trash", {"folder": folder})
        )
        self.assertFalse(FileOperation.objects.exists())
        self.assertIsNone(File.objects.get(pk=self.their_file.pk).deleted_at)

    def test_on_the_archive(self):
        self.assert_same_refusal(
            lambda folder: self.client.post(
                DOWNLOAD, {"query": {"folder": folder}}, format="json"
            )
        )

    def test_on_the_actions_of_a_batch(self):
        self.assert_same_refusal(lambda folder: self.actions(query={"folder": folder}))

    def test_someone_elses_tag_is_unknown(self):
        tag = Tag.objects.create(owner=self.bob, name="Theirs")
        hidden = self.batch("favorite", {"tag": str(tag.pk)})
        absent = self.batch("favorite", {"tag": str(uuid.uuid4())})
        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(hidden.content, absent.content)

    def test_a_group_folder_the_caller_left_is_unknown(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        folder = tree.create_folder(self.alice, "Team", group=team)
        self.assertEqual(
            self.batch("favorite", {"folder": str(folder.pk)}).status_code, 204
        )
        self.alice.groups.remove(team)
        self.assert_same_refusal(
            lambda uuid_: self.batch(
                "favorite",
                {"folder": str(folder.pk) if uuid_ == str(self.theirs.pk) else uuid_},
            )
        )

    def test_a_trashed_folder_is_unknown(self):
        trash.trash_item(self.alice, self.docs)
        response = self.batch("favorite", self.in_docs())
        self.assertEqual(response.json(), {"query": {"folder": [UNREACHABLE]}})


class QueryBatchTests(QueryFixture):
    def test_nothing_changes_when_one_node_refuses(self):
        response = self.batch("pin", self.in_docs())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["query"])
        self.assertFalse(PinnedFolder.objects.exists())

    def test_the_folders_of_a_listing_are_pinned(self):
        response = self.batch("pin", self.in_docs(node_type=["folder"]))
        self.assertEqual(response.status_code, 204)
        pinned = PinnedFolder.objects.filter(owner=self.alice)
        self.assertEqual(
            list(pinned.values_list("folder_id", flat=True)), [self.sub.pk]
        )

    def test_a_listing_is_tagged(self):
        tag = Tag.objects.create(owner=self.alice, name="Work")
        response = self.batch("tag", self.in_docs(q="b"), {"tag": str(tag.pk)})
        self.assertEqual(response.status_code, 204)
        tagged = FileTag.objects.filter(tag=tag).values_list("file_id", flat=True)
        self.assertEqual(set(tagged), {self.sub.pk, self.budget.pk})

    def test_the_trash_takes_no_mark(self):
        trash.trash_item(self.alice, self.report)
        response = self.batch("favorite", {"view": "trash"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.favorites(), set())

    def test_an_empty_listing_changes_nothing(self):
        response = self.batch("favorite", self.in_docs(q="no such name"))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.favorites(), set())

    def test_a_listing_longer_than_a_statement_binds(self):
        for index in range(40):
            self.file(f"bulk-{index}.txt", self.sub)
        with sqlite_parameter_limit(30):
            response = self.batch("favorite", {"folder": str(self.sub.pk)})
        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(len(self.favorites()), 40)


class QueryOperationTests(QueryFixture):
    def test_a_listing_is_trashed(self):
        response = self.operate("trash", self.in_docs(exclude=[str(self.budget.pk)]))
        self.assertEqual(response.status_code, 202, response.content)
        report = response.json()
        self.assertEqual((report["status"], report["total"]), ("completed", 2))
        live = File.objects.filter(parent=self.docs, deleted_at__isnull=True)
        self.assertEqual(
            set(live.values_list("name", flat=True)), {"budget.txt", ".secret"}
        )

    def test_the_items_are_those_listed_when_the_request_is_served(self):
        with patch.object(run_file_operation, "delay"):
            response = self.client.post(
                OPERATIONS, {"kind": "trash", "query": self.in_docs()}, format="json"
            )
        late = self.file("late.txt", self.docs)
        _run_now(response.json()["uuid"])
        self.assertIsNone(File.objects.get(pk=late.pk).deleted_at)
        self.assertIsNotNone(File.objects.get(pk=self.report.pk).deleted_at)

    def test_the_items_go_in_listing_order(self):
        with patch.object(run_file_operation, "delay"):
            response = self.client.post(
                OPERATIONS, {"kind": "trash", "query": self.in_docs()}, format="json"
            )
        operation = FileOperation.objects.get(pk=response.json()["uuid"])
        self.assertEqual(
            [item["uuid"] for item in operation.items],
            [str(self.sub.pk), str(self.budget.pk), str(self.report.pk)],
        )

    def test_the_items_follow_the_sort_the_query_names(self):
        with patch.object(run_file_operation, "delay"):
            response = self.client.post(
                OPERATIONS,
                {"kind": "trash", "query": self.in_docs(ordering="-name")},
                format="json",
            )
        operation = FileOperation.objects.get(pk=response.json()["uuid"])
        self.assertEqual(
            [item["uuid"] for item in operation.items],
            [str(self.sub.pk), str(self.report.pk), str(self.budget.pk)],
        )

    def test_a_sort_the_view_does_not_have_is_refused_under_its_name(self):
        trash.trash_item(self.alice, self.report)
        response = self.operate("purge", {"view": "trash", "ordering": "favorite"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["query"]), ["ordering"])
        self.assertFalse(FileOperation.objects.exists())

    def test_a_copy_takes_one_conflict_choice_for_every_node(self):
        target = tree.create_folder(self.alice, "Target")
        self.file("report.txt", target, body=b"old")
        response = self.operate(
            "copy",
            self.in_docs(node_type=["file"]),
            target=str(target.pk),
            on_conflict="skip",
        )
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(response.json()["counts"], {"done": 1, "skipped": 1})
        copied = File.objects.filter(parent=target, deleted_at__isnull=True)
        self.assertEqual(
            set(copied.values_list("name", flat=True)), {"report.txt", "budget.txt"}
        )

    def test_a_move_needs_its_destination(self):
        response = self.operate("move", self.in_docs())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["target"])

    def test_only_a_transfer_takes_a_conflict_choice(self):
        response = self.operate("trash", self.in_docs(), on_conflict="skip")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["on_conflict"])

    def test_items_carry_their_own_conflict_choice(self):
        body = {
            "kind": "copy",
            "target": None,
            "items": [{"uuid": str(self.report.pk)}],
            "on_conflict": "skip",
        }
        response = self.client.post(OPERATIONS, body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["on_conflict"])

    def test_items_and_a_query_together_are_refused(self):
        body = {
            "kind": "trash",
            "items": [{"uuid": str(self.report.pk)}],
            "query": self.in_docs(),
        }
        response = self.client.post(OPERATIONS, body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["query"])

    def test_emptying_the_trash_takes_no_query(self):
        response = self.operate("empty_trash", {"view": "trash"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["query"])

    def test_the_trash_is_restored_whole(self):
        trash.trash_item(self.alice, self.report)
        trash.trash_item(self.alice, self.budget)
        response = self.operate("restore", {"view": "trash"})
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(response.json()["counts"], {"done": 2})
        self.assertIsNone(File.objects.get(pk=self.report.pk).deleted_at)


class QueryDownloadTests(QueryFixture):
    def names(self, response):
        archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
        return set(archive.namelist())

    def test_a_listing_goes_in_one_archive(self):
        self.file("deep.txt", self.sub)
        response = self.client.post(
            DOWNLOAD,
            {"query": self.in_docs(exclude=[str(self.budget.pk)])},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(response), {"report.txt", "Sub/deep.txt"})

    def test_uuids_still_name_an_archive(self):
        response = self.client.post(
            DOWNLOAD, {"uuids": [str(self.report.pk)]}, format="json"
        )
        self.assertEqual(self.names(response), {"report.txt"})

    def test_the_trash_holds_nothing_to_download(self):
        trash.trash_item(self.alice, self.report)
        response = self.client.post(
            DOWNLOAD, {"query": {"view": "trash"}}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(response), set())
