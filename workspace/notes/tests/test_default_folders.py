"""Tests for the Notes/Journal default-folder bootstrap."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import tree
from workspace.notes.ui.views import _ensure_default_folders
from workspace.users.services.settings import get_setting

User = get_user_model()


class ReturningVisitTests(TestCase):
    """Once the folders exist, opening Notes writes nothing.

    On SQLite every transaction takes the write lock at BEGIN, and a request
    holding it while it waits on the cache stops every other writer of the
    instance - in a gevent worker, every request of the worker.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="returning", password="p")
        self.client.force_login(self.user)
        self.client.get("/notes")

    def test_a_returning_visit_opens_no_transaction(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get("/notes")

        self.assertEqual(response.status_code, 200)
        statements = [query["sql"] for query in queries.captured_queries]
        self.assertTrue(statements)
        self.assertEqual(
            [sql for sql in statements if not sql.lstrip().startswith("SELECT")], []
        )

    def test_the_first_visit_still_creates_the_folders(self):
        prefs = get_setting(self.user, "notes", "preferences")
        notes = File.objects.get(uuid=prefs["defaultFolderUuid"])
        journal = File.objects.get(uuid=prefs["journalFolderUuid"])

        self.assertEqual((notes.name, notes.parent_id), ("Notes", None))
        self.assertEqual((journal.name, journal.parent_id), ("Journal", notes.uuid))


class EnsureDefaultFoldersTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="journalroot",
            email="jroot@test.com",
            password="pass",
        )

    def tearDown(self):
        cache.clear()

    def test_a_root_folder_named_journal_stays_where_the_user_put_it(self):
        root_journal = tree.create_folder(self.user, "Journal")
        note = tree.create_file(
            self.user,
            "plan.md",
            parent=root_journal,
            content=ContentFile(b"mine", name="plan.md"),
        )

        _ensure_default_folders(self.user)

        root_journal.refresh_from_db()
        note.refresh_from_db()
        self.assertIsNone(root_journal.parent_id)
        self.assertEqual(note.parent_id, root_journal.uuid)
        journal_uuid = get_setting(self.user, "notes", "preferences")[
            "journalFolderUuid"
        ]
        self.assertNotEqual(journal_uuid, str(root_journal.uuid))
        journal = root_journal.__class__.objects.get(uuid=journal_uuid)
        self.assertEqual(journal.name, "Journal")
        self.assertEqual(journal.parent.name, "Notes")

    def test_an_existing_notes_journal_is_adopted(self):
        notes = tree.create_folder(self.user, "Notes")
        inner_journal = tree.create_folder(self.user, "Journal", parent=notes)

        _ensure_default_folders(self.user)

        self.assertEqual(
            get_setting(self.user, "notes", "preferences")["journalFolderUuid"],
            str(inner_journal.uuid),
        )


class TakenNameTests(IsolatedMediaRootMixin, TestCase):
    """The user already has something called Notes or Journal."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="taken", password="p")
        self.client.force_login(self.user)

    def _open_notes(self):
        """The Notes and Journal folders two visits settle on."""
        chosen = []
        for _ in range(2):
            self.assertEqual(self.client.get("/notes").status_code, 200)
            prefs = get_setting(self.user, "notes", "preferences")
            chosen.append((prefs["defaultFolderUuid"], prefs["journalFolderUuid"]))
        self.assertEqual(chosen[0], chosen[1])
        return [File.objects.get(uuid=uuid) for uuid in chosen[0]]

    def test_folders_in_another_case_are_adopted(self):
        existing_notes = tree.create_folder(self.user, "notes")
        existing_journal = tree.create_folder(
            self.user, "JOURNAL", parent=existing_notes
        )

        notes, journal = self._open_notes()

        self.assertEqual(notes, existing_notes)
        self.assertEqual(journal, existing_journal)

    def test_files_holding_the_names_are_left_alone(self):
        tree.create_file(self.user, "notes", content=ContentFile(b"mine", name="notes"))

        notes, journal = self._open_notes()

        self.assertEqual((notes.name, notes.parent_id), ("Notes (Copy)", None))
        self.assertEqual((journal.name, journal.parent_id), ("Journal", notes.uuid))
        self.assertEqual(
            File.objects.get(owner=self.user, name="notes").node_type,
            File.NodeType.FILE,
        )

    def test_a_file_holding_the_journals_name(self):
        existing = tree.create_folder(self.user, "Notes")
        tree.create_file(
            self.user,
            "Journal",
            parent=existing,
            content=ContentFile(b"mine", name="Journal"),
        )

        notes, journal = self._open_notes()

        self.assertEqual(notes, existing)
        self.assertEqual(
            (journal.name, journal.parent_id), ("Journal (Copy)", notes.uuid)
        )


class EnsureDefaultFoldersMalformedPrefsTests(TestCase):
    """User-controlled prefs may contain non-UUID strings; the bootstrap
    must not crash with ValidationError -> 500."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="badprefs",
            email="bp@test.com",
            password="pass",
        )

    def tearDown(self):
        cache.clear()

    def test_malformed_default_folder_uuid_does_not_crash(self):
        """Regression: a non-UUID ``defaultFolderUuid`` (set via the
        user-settings API) used to crash _ensure_default_folders because
        UUIDField.to_python raised ValidationError on filter(uuid=...)."""
        from workspace.users.services.settings import set_setting

        set_setting(
            self.user,
            "notes",
            "preferences",
            {
                "defaultFolderUuid": "not-a-uuid",
                "journalFolderUuid": "also-bad",
            },
        )

        # Did not raise: malformed UUIDs fall back to "no preference",
        # so the bootstrap creates fresh folders as if no prefs existed.
        prefs, changed = _ensure_default_folders(self.user)
        self.assertTrue(changed)
        # The bootstrap rewrote prefs with valid UUIDs.
        from uuid import UUID

        UUID(prefs["defaultFolderUuid"])
        UUID(prefs["journalFolderUuid"])
