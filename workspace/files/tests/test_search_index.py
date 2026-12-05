from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APITestCase

from workspace.common.documents import extraction
from workspace.common.search import apply_fulltext, fts5_available
from workspace.common.tests.office_fixtures import make_docx
from workspace.common.tests.pdf_fixtures import make_pdf
from workspace.core.events import subscriber_name, subscriber_registry
from workspace.core.tests.subscribers import about
from workspace.files.events import (
    FileCreated,
    FileMoved,
    FileRenamed,
    FileRestored,
    FileUpdated,
)
from workspace.files.models import File, SearchIndexState
from workspace.files.services import trash, tree
from workspace.files.services.processors import get_processor
from workspace.files.services.search_events import index_on_event
from workspace.files.services.search_index import (
    EXTRACTOR_VERSION,
    FILES_FTS,
    build_document,
    build_documents,
    index_file,
    index_node,
    pending_search_qs,
    unindex_file,
    write_documents,
)
from workspace.files.services.wopi.tokens import mint_access_token

from .catch_up import run_catch_up

User = get_user_model()


class BuildDocumentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")

    def test_folder_document_is_name_only(self):
        folder = File.objects.create(
            name="Recipes", node_type=File.NodeType.FOLDER, owner=self.user
        )
        self.assertEqual(build_document(folder), {"name": "Recipes", "body": ""})

    def test_note_document_carries_the_body(self):
        note = File.objects.create(
            name="note.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            owner=self.user,
            content=ContentFile(b"the kraken sleeps", name="note.md"),
        )
        doc = build_document(note)
        self.assertEqual(doc["name"], "note.md")
        self.assertIn("kraken", doc["body"])

    def test_binary_document_is_name_only(self):
        img = File.objects.create(
            name="photo.png",
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            owner=self.user,
            content=ContentFile(b"\x89PNG\xff\xfe", name="photo.png"),
        )
        self.assertEqual(build_document(img)["body"], "")


class _FtsTestCase(TestCase):
    """Runs against the real FTS table created by the migration."""

    def setUp(self):
        if connection.vendor != "sqlite" or not fts5_available():
            self.skipTest("SQLite + FTS5 required")
        self.user = User.objects.create_user(username="alice", password="pw")

    def _note(self, name, body):
        return File.objects.create(
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            owner=self.user,
            content=ContentFile(body, name=name),
        )

    def _matches(self, match):
        with connection.cursor() as c:
            c.execute(
                f"SELECT rowid FROM {FILES_FTS.fts_table} "
                f"WHERE {FILES_FTS.fts_table} MATCH %s",
                [match],
            )
            return {row[0] for row in c.fetchall()}

    def _rowid(self, file_obj):
        file_obj.refresh_from_db(fields=["fts_rowid"])
        return file_obj.fts_rowid


class IndexWriteTests(_FtsTestCase):
    def test_indexing_makes_the_body_searchable(self):
        note = self._note("groceries.md", b"buy some saffron")
        index_file(note)
        self.assertEqual(self._matches('"saffron"'), {self._rowid(note)})

    def test_reindexing_reflects_an_edit(self):
        note = self._note("groceries.md", b"buy some saffron")
        index_file(note)
        note.content.save("groceries.md", ContentFile(b"buy some paprika"), save=True)
        index_file(note)
        self.assertEqual(self._matches('"saffron"'), set())
        self.assertEqual(self._matches('"paprika"'), {self._rowid(note)})

    def test_unindexing_removes_the_document(self):
        note = self._note("groceries.md", b"buy some saffron")
        index_file(note)
        unindex_file(note)
        self.assertEqual(self._matches('"saffron"'), set())

    def test_trashing_keeps_the_document(self):
        # The row survives a soft delete and the access querysets already hide
        # it, so re-indexing on trash would be wasted work.
        note = self._note("groceries.md", b"buy some saffron")
        index_file(note)
        trash.soft_delete(note)
        self.assertEqual(self._matches('"saffron"'), {self._rowid(note)})

    def test_hard_delete_removes_the_document(self):
        note = self._note("groceries.md", b"buy some saffron")
        index_file(note)
        rowid = self._rowid(note)
        note.delete()
        self.assertNotIn(rowid, self._matches('"saffron"'))

    def test_cascade_delete_removes_descendant_documents(self):
        folder = File.objects.create(
            name="Kitchen", node_type=File.NodeType.FOLDER, owner=self.user
        )
        note = self._note("groceries.md", b"buy some saffron")
        note.parent = folder
        note.save()
        index_file(note)
        rowid = self._rowid(note)
        folder.delete()
        self.assertNotIn(rowid, self._matches('"saffron"'))

    def test_an_unreadable_blob_still_indexes_the_name(self):
        note = self._note("recipes.md", b"buy some saffron")
        note.content.storage.delete(note.content.name)
        self.assertTrue(index_file(note))
        self.assertEqual(self._matches('"recipes"'), {self._rowid(note)})

    def test_unindex_file_swallows_backend_failures(self):
        # A failed unindex must not break the delete it is hooked into.
        note = self._note("groceries.md", b"x")
        with mock.patch(
            "workspace.files.services.search_index.drop_document",
            side_effect=RuntimeError("boom"),
        ):
            self.assertFalse(unindex_file(note))

    def test_index_file_swallows_backend_failures(self):
        note = self._note("groceries.md", b"x")
        with mock.patch(
            "workspace.files.services.search_index.index_document",
            side_effect=RuntimeError("boom"),
        ):
            self.assertFalse(index_file(note))


class SearchCatchUpTests(_FtsTestCase):
    def test_indexes_existing_files(self):
        note = self._note("old.md", b"forgotten wisdom")

        run_catch_up("search_index")

        self.assertEqual(self._matches('"wisdom"'), {self._rowid(note)})

    def test_a_rename_its_event_missed_is_indexed_again(self):
        note = self._note("old.md", b"x")
        index_file(note)
        File.objects.filter(pk=note.pk).update(name="renamed.md")

        self.assertEqual(run_catch_up("search_index"), 1)

        self.assertEqual(self._matches('"renamed"'), {self._rowid(note)})
        self.assertEqual(run_catch_up("search_index"), 0)


class PendingSearchTests(TestCase):
    """What the catch-up indexes, read from SearchIndexState alone."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")

    def _note(self, name="old.md", body=b"x"):
        return tree.create_file(self.user, name, content=ContentFile(body, name=name))

    def _pending(self, **kwargs):
        return set(pending_search_qs(**kwargs).values_list("pk", flat=True))

    def test_registered_with_the_catch_up(self):
        self.assertIs(get_processor("search_index").process, index_file)

    def test_a_never_indexed_file_is_pending(self):
        note = self._note()
        self.assertEqual(self._pending(), {note.pk})

    def test_an_indexed_file_is_not_pending(self):
        note = self._note()
        self.assertTrue(index_file(note))

        self.assertEqual(self._pending(), set())
        self.assertEqual(self._pending(reanalyze=True), {note.pk})

    def test_a_rename_is_pending(self):
        note = self._note()
        index_file(note)
        File.objects.filter(pk=note.pk).update(name="renamed.md")
        self.assertEqual(self._pending(), {note.pk})

    def test_an_edit_is_pending(self):
        note = self._note()
        index_file(note)
        File.objects.filter(pk=note.pk).update(content_hash="f" * 64)
        self.assertEqual(self._pending(), {note.pk})

    def test_a_newer_extractor_makes_every_document_pending(self):
        note = self._note()
        index_file(note)

        with mock.patch(
            "workspace.files.services.search_index.EXTRACTOR_VERSION",
            EXTRACTOR_VERSION + 1,
        ):
            self.assertEqual(self._pending(), {note.pk})

    def test_folders_are_indexed_by_name(self):
        folder = tree.create_folder(self.user, "Docs")
        self.assertEqual(self._pending(), {folder.pk})

    def test_trashed_files_are_not_pending(self):
        note = self._note()
        trash.trash_subtree(note)
        self.assertEqual(self._pending(), set())

    def test_unindexing_makes_the_file_pending_again(self):
        note = self._note()
        index_file(note)

        self.assertTrue(unindex_file(note))

        self.assertEqual(self._pending(), {note.pk})

    def test_the_state_records_what_the_document_was_built_from(self):
        note = self._note("groceries.md")

        index_file(note)

        state = SearchIndexState.objects.get(file=note)
        self.assertEqual(state.name, "groceries.md")
        self.assertEqual(state.content_hash, note.content_hash)
        self.assertEqual(state.extractor_version, EXTRACTOR_VERSION)

    def test_a_batch_checks_its_rows_exist_in_one_query(self):
        notes = [self._note(f"n{i}.md") for i in range(4)]
        documents = build_documents(notes)

        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(write_documents(documents), 4)

        existence_checks = [
            q["sql"]
            for q in ctx.captured_queries
            if q["sql"].startswith("SELECT")
            and 'FROM "files_file" WHERE "files_file"."uuid" ' in q["sql"]
        ]
        self.assertEqual(len(existence_checks), 1)
        self.assertEqual(SearchIndexState.objects.count(), 4)

    def test_the_blob_is_read_outside_the_write_transaction(self):
        """SQLite opens transactions IMMEDIATE: extracting inside one would
        hold the write lock for as long as the blob takes to read."""
        note = self._note()
        outer = len(connection.atomic_blocks)
        depth_while_reading = []

        def read(file_obj):
            depth_while_reading.append(len(connection.atomic_blocks))
            return ""

        with mock.patch(
            "workspace.files.services.search_index.extract_text", side_effect=read
        ):
            self.assertTrue(index_file(note))

        self.assertEqual(depth_while_reading, [outer])

    def test_a_failed_index_records_no_state(self):
        note = self._note()
        with mock.patch(
            "workspace.files.services.search_index.index_document",
            side_effect=RuntimeError("boom"),
        ):
            self.assertFalse(index_file(note))
        self.assertFalse(SearchIndexState.objects.exists())


class SubscriberTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.file = File.objects.create(
            name="note.md", node_type=File.NodeType.FILE, owner=self.user
        )

    def _run(self, event_cls):
        with mock.patch(
            "workspace.files.services.search_events.index_node"
        ) as index_node:
            index_on_event(about(event_cls, self.file.pk))
        return index_node

    def test_new_content_writes_the_document_again(self):
        self._run(FileUpdated).assert_called_once_with(
            str(self.file.pk), include_descendants=False
        )

    def test_a_rename_writes_the_document_again(self):
        self._run(FileRenamed).assert_called_once_with(
            str(self.file.pk), include_descendants=False
        )

    def test_a_return_from_the_trash_writes_the_document_again(self):
        self._run(FileRestored).assert_called_once_with(
            str(self.file.pk), include_descendants=False
        )

    def test_a_creation_also_covers_descendants(self):
        # A copied folder announces one creation, for its root; the copied
        # subtree would otherwise stay unindexed.
        self._run(FileCreated).assert_called_once_with(
            str(self.file.pk), include_descendants=True
        )

    def test_a_move_is_not_followed(self):
        subscriber = subscriber_registry.get(subscriber_name(index_on_event))

        self.assertFalse(subscriber.hears(FileMoved.type))


class IndexNodeTests(_FtsTestCase):
    def test_unknown_uuid_is_reported_not_raised(self):
        result = index_node("00000000-0000-0000-0000-000000000000", False)
        self.assertEqual(result["status"], "not_found")

    def test_malformed_uuid_is_reported_not_raised(self):
        self.assertEqual(index_node("not-a-uuid")["status"], "not_found")

    def test_descendants_are_indexed_with_the_root(self):
        folder = File.objects.create(
            name="Kitchen", node_type=File.NodeType.FOLDER, owner=self.user
        )
        File.objects.create(
            name="child.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            parent=folder,
            owner=self.user,
            content=ContentFile(b"nested cardamom", name="child.md"),
        )
        result = index_node(str(folder.pk), True)
        self.assertEqual(result["indexed"], 2)
        with connection.cursor() as c:
            c.execute(
                f"SELECT count(*) FROM {FILES_FTS.fts_table} "
                f"WHERE {FILES_FTS.fts_table} MATCH %s",
                ['"cardamom"'],
            )
            self.assertEqual(c.fetchone()[0], 1)


class ContentIsNeverPersistedTests(_FtsTestCase):
    """The blob stays the single copy of the content.

    What lands in the database is an inverted index, never the prose: the
    lexemes are there by design, the document is not recoverable from them,
    and no ordinary column ever receives the text.
    """

    PHRASE = "zqxjvwphrase"

    def _indexed_note(self):
        note = self._note("minutes.md", f"the {self.PHRASE} was noted".encode())
        index_file(note)
        return note

    def test_the_document_cannot_be_read_back(self):
        # A contentless FTS5 table answers every column with NULL: it knows
        # which rows contain a term, not what those rows said.
        note = self._indexed_note()
        with connection.cursor() as c:
            c.execute(
                f"SELECT name, body FROM {FILES_FTS.fts_table} WHERE rowid = %s",
                [self._rowid(note)],
            )
            self.assertEqual(c.fetchone(), (None, None))

    def test_the_fts5_table_has_no_content_shadow_table(self):
        # The shadow table FTS5 creates for an external-content index is what
        # would hold the text; content='' must keep it from existing.
        with connection.cursor() as c:
            c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s",
                [f"{FILES_FTS.fts_table}_content"],
            )
            self.assertIsNone(c.fetchone())

    def test_no_ordinary_table_holds_the_text(self):
        # Guards against the obvious regression: a `search_text` column added
        # to files_file, or any other second copy of the prose. FTS shadow
        # tables are excluded - storing lexemes is their job.
        self._indexed_note()
        with connection.cursor() as c:
            c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%%' AND name NOT LIKE %s",
                [f"{FILES_FTS.fts_table}%"],
            )
            tables = [row[0] for row in c.fetchall()]
            offenders = [t for t in tables if self._table_contains(c, t, self.PHRASE)]
        self.assertEqual(offenders, [])

    @staticmethod
    def _table_contains(cursor, table, needle):
        cursor.execute(f'SELECT * FROM "{table}"')
        for row in cursor.fetchall():
            for value in row:
                if isinstance(value, str) and needle in value:
                    return True
                if isinstance(value, bytes) and needle.encode() in value:
                    return True
        return False


class SurvivesATableRebuildTests(TransactionTestCase):
    """The index must outlive a migration that rewrites files_file.

    Django's SQLite schema editor rebuilds a table for many operations - any
    AddField reaches it - by creating a copy, moving the rows across and
    renaming. Implicit rowids are NOT carried over, so an index keyed on them
    silently starts answering with the wrong files. TransactionTestCase
    because the rebuild commits.
    """

    def setUp(self):
        if connection.vendor != "sqlite" or not fts5_available():
            self.skipTest("SQLite + FTS5 required")
        self.user = User.objects.create_user(username="alice", password="pw")

    def _note(self, name, body):
        note = File.objects.create(
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            owner=self.user,
            content=ContentFile(body, name=name),
        )
        index_file(note)
        return note

    def _search(self, term):
        return [
            f.name
            for f in apply_fulltext(
                File.objects.filter(owner=self.user), term, index=FILES_FTS
            )
        ]

    @staticmethod
    def _rebuild_files_file():
        """What Django's SQLite backend does for an AddField, in miniature.

        Foreign keys off, as the schema editor has them: rows in other tables
        point at files_file, and dropping it with the checks on would fail.
        """
        with connection.constraint_checks_disabled(), connection.cursor() as c:
            c.execute("SELECT sql FROM sqlite_master WHERE name = 'files_file'")
            create_sql = c.fetchone()[0].replace("files_file", "new__files_file", 1)
            c.execute("SELECT name FROM pragma_table_info('files_file')")
            cols = ", ".join(f'"{row[0]}"' for row in c.fetchall())
            c.execute(create_sql)
            # ORDER BY reverses the insertion order, so every implicit rowid
            # moves - the same outcome as a real rebuild, made deterministic.
            c.execute(
                f"INSERT INTO new__files_file ({cols}) "
                f"SELECT {cols} FROM files_file ORDER BY name DESC"
            )
            c.execute("DROP TABLE files_file")
            c.execute("ALTER TABLE new__files_file RENAME TO files_file")

    def test_search_still_finds_the_right_file_after_a_rebuild(self):
        self._note("alpha.md", b"the kraken sleeps")
        self._note("beta.md", b"the marina is closed")
        self.assertEqual(self._search("kraken"), ["alpha.md"])

        self._rebuild_files_file()

        self.assertEqual(self._search("kraken"), ["alpha.md"])
        self.assertEqual(self._search("marina"), ["beta.md"])

    def test_the_implicit_rowids_really_did_move(self):
        # Guards the guard: if a future Django stopped reassigning rowids the
        # test above would pass for the wrong reason and stop proving anything.
        self._note("alpha.md", b"body one")
        self._note("beta.md", b"body two")
        before = self._implicit_rowids()
        self._rebuild_files_file()
        self.assertNotEqual(before, self._implicit_rowids())

    @staticmethod
    def _implicit_rowids():
        with connection.cursor() as c:
            c.execute("SELECT uuid, rowid FROM files_file ORDER BY uuid")
            return dict(c.fetchall())


class KeyAssignmentTests(_FtsTestCase):
    """The FTS key is derived from the uuid, and the database arbitrates it."""

    def test_the_key_is_derived_from_the_uuid(self):
        note = self._note("a.md", b"body")
        index_file(note)
        note.refresh_from_db()
        self.assertEqual(note.fts_rowid, note.uuid.int & ((1 << 63) - 1))

    def test_reindexing_keeps_the_same_key(self):
        note = self._note("a.md", b"body")
        index_file(note)
        note.refresh_from_db()
        first = note.fts_rowid
        index_file(note)
        note.refresh_from_db()
        self.assertEqual(note.fts_rowid, first)

    def test_a_taken_key_is_stepped_over_not_shared(self):
        # Two files sharing one key would silently merge their documents. The
        # unique constraint makes the database refuse it; the next candidate
        # is tried. Forced here by parking the derived key on another row.
        victim = self._note("victim.md", b"unrelated")
        note = self._note("note.md", b"a rare gorgonzola reference")
        File.objects.filter(pk=victim.pk).update(
            fts_rowid=note.uuid.int & ((1 << 63) - 1)
        )

        self.assertTrue(index_file(note))
        note.refresh_from_db()
        self.assertIsNotNone(note.fts_rowid)
        self.assertNotEqual(note.fts_rowid, victim.uuid.int & ((1 << 63) - 1))
        self.assertEqual(self._matches('"gorgonzola"'), {note.fts_rowid})


class DocumentBackfillTests(_FtsTestCase):
    """Files uploaded before an extractor existed are picked up by the catch-up."""

    def _document(self, name, mime, payload):
        return File.objects.create(
            name=name,
            node_type=File.NodeType.FILE,
            mime_type=mime,
            owner=self.user,
            size=len(payload),
            content=ContentFile(payload, name=name),
        )

    def test_catch_up_indexes_a_pdf_uploaded_before_the_extractor_existed(self):
        report = self._document(
            "report.pdf", "application/pdf", make_pdf(["quarterly budget"])
        )
        self.assertEqual(self._matches('"budget"'), set())

        run_catch_up("search_index")

        self.assertEqual(self._matches('"budget"'), {self._rowid(report)})

    def test_catch_up_indexes_office_documents(self):
        minutes = self._document(
            "minutes.docx", extraction.DOCX, make_docx(["the treasurer resigned"])
        )
        run_catch_up("search_index")
        self.assertEqual(self._matches('"treasurer"'), {self._rowid(minutes)})

    def test_a_documents_author_and_title_are_searchable(self):
        engine = self._document(
            "notes.docx",
            extraction.DOCX,
            make_docx(
                ["a body that names nobody"],
                properties={"title": "Analytical Engine", "author": "Ada Lovelace"},
            ),
        )
        run_catch_up("search_index")

        self.assertEqual(self._matches('"lovelace"'), {self._rowid(engine)})
        self.assertEqual(self._matches('"analytical"'), {self._rowid(engine)})

    def test_an_unreadable_document_does_not_stop_the_catch_up(self):
        self._document("broken.pdf", "application/pdf", b"%PDF-1.4 truncated")
        readable = self._document(
            "good.docx", extraction.DOCX, make_docx(["the treasurer resigned"])
        )
        run_catch_up("search_index")
        self.assertEqual(self._matches('"treasurer"'), {self._rowid(readable)})


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class WopiSaveReindexTests(_FtsTestCase):
    def test_saving_through_the_office_editor_reindexes_the_new_body(self):
        report = tree.create_file(
            owner=self.user,
            name="report.docx",
            content=SimpleUploadedFile(
                "report.docx", make_docx(["first draft"]), content_type=extraction.DOCX
            ),
            acting_user=self.user,
        )
        index_file(report)
        self.assertEqual(self._matches('"draft"'), {self._rowid(report)})

        url = reverse("wopi-file-contents", kwargs={"uuid": report.uuid})
        token = mint_access_token(self.user, report.uuid, True)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"{url}?access_token={token}",
                data=make_docx(["final version"]),
                content_type="application/octet-stream",
                headers={"X-WOPI-Override": "PUT"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._matches('"draft"'), set())
        self.assertEqual(self._matches('"version"'), {self._rowid(report)})


class OffRequestExtractionTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.client.force_authenticate(user=self.user)

    def test_uploading_a_document_extracts_nothing_on_the_request_thread(self):
        # Reading a blob and parsing a document is far too slow to sit in a
        # response; it has to be deferred, not merely fast.
        upload = SimpleUploadedFile(
            "report.pdf", make_pdf(["quarterly budget"]), content_type="application/pdf"
        )
        with mock.patch(
            "workspace.files.services.search_index.extract_text"
        ) as extract:
            with self.captureOnCommitCallbacks() as callbacks:
                response = self.client.post(
                    "/api/v1/files",
                    {"name": "report.pdf", "node_type": "file", "file": upload},
                    format="multipart",
                )

        self.assertEqual(response.status_code, 201)
        extract.assert_not_called()
        # Deferred, not skipped: the commit hook that queues the work is there.
        self.assertTrue(callbacks)
