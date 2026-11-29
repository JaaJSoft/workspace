from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from workspace.files.models import File
from workspace.users.services.settings import set_setting

User = get_user_model()

URL = "/api/v1/notes/journal-entries"


class JournalEntryListTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass123")
        self.journal = self._folder(self.user, "Journal")
        set_setting(
            self.user,
            "notes",
            "preferences",
            {"journalFolderUuid": str(self.journal.uuid)},
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def tearDown(self):
        cache.clear()

    def _folder(self, owner, name, parent=None):
        return File.objects.create(
            owner=owner, name=name, node_type=File.NodeType.FOLDER, parent=parent
        )

    def _note(self, name, parent=None, owner=None):
        return File.objects.create(
            owner=owner or self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            parent=parent or self.journal,
        )

    def _days(self, query=""):
        response = self.client.get(URL + query)
        self.assertEqual(response.status_code, 200, response.content)
        return [entry["date"] for entry in response.json()]

    def test_an_entry_is_the_note_of_a_day(self):
        note = self._note("2026-11-03.md")

        response = self.client.get(URL)

        self.assertEqual(
            response.json(),
            [{"uuid": str(note.uuid), "name": "2026-11-03.md", "date": "2026-11-03"}],
        )

    def test_entries_are_listed_oldest_first(self):
        for name in ("2026-11-03.md", "2025-12-31.md", "2026-01-15.md"):
            self._note(name)

        self.assertEqual(self._days(), ["2025-12-31", "2026-01-15", "2026-11-03"])

    def test_a_note_not_named_after_a_day_is_left_out(self):
        self._note("2026-11-03.md")
        for name in (
            "ideas.md",
            "2026-11-04 meeting.md",
            "2026-11-05.txt",
            "2026-13-01.md",
            "2026-11-4.md",
        ):
            self._note(name)

        self.assertEqual(self._days(), ["2026-11-03"])

    def test_the_window_holds_both_of_its_ends(self):
        for name in (
            "2026-10-31.md",
            "2026-11-01.md",
            "2026-11-15.md",
            "2026-11-30.md",
            "2026-12-01.md",
        ):
            self._note(name)

        self.assertEqual(
            self._days("?date_after=2026-11-01&date_before=2026-11-30"),
            ["2026-11-01", "2026-11-15", "2026-11-30"],
        )

    def test_an_open_window_keeps_everything_on_its_open_side(self):
        for name in ("2026-10-31.md", "2026-11-01.md", "2026-12-01.md"):
            self._note(name)

        self.assertEqual(
            self._days("?date_after=2026-11-01"), ["2026-11-01", "2026-12-01"]
        )
        self.assertEqual(
            self._days("?date_before=2026-11-01"), ["2026-10-31", "2026-11-01"]
        )

    def test_a_malformed_date_is_refused(self):
        response = self.client.get(URL + "?date_after=2026-11-31")

        self.assertEqual(response.status_code, 400)
        self.assertIn("date", response.json())

    def test_a_note_outside_the_journal_folder_is_left_out(self):
        other = self._folder(self.user, "Other")
        sub = self._folder(self.user, "Sub", parent=self.journal)
        self._note("2026-11-03.md", parent=other)
        self._note("2026-11-04.md", parent=sub)

        self.assertEqual(self._days(), [])

    def test_a_trashed_note_is_left_out(self):
        note = self._note("2026-11-03.md")
        note.deleted_at = timezone.now()
        note.save(update_fields=["deleted_at"])

        self.assertEqual(self._days(), [])

    def test_no_journal_folder_lists_nothing(self):
        self._note("2026-11-03.md")
        set_setting(self.user, "notes", "preferences", {})

        self.assertEqual(self._days(), [])

    def test_a_journal_folder_of_someone_else_lists_nothing(self):
        bob = User.objects.create_user(username="bob", password="pass123")
        bobs_journal = self._folder(bob, "Journal")
        self._note("2026-11-03.md", parent=bobs_journal, owner=bob)
        set_setting(
            self.user,
            "notes",
            "preferences",
            {"journalFolderUuid": str(bobs_journal.uuid)},
        )

        self.assertEqual(self._days(), [])

    def test_a_page_is_bounded_by_limit(self):
        for day in range(1, 6):
            self._note(f"2026-11-0{day}.md")

        response = self.client.get(URL + "?limit=2")

        self.assertEqual(
            [entry["date"] for entry in response.json()], ["2026-11-01", "2026-11-02"]
        )
        self.assertEqual(response["X-Has-More"], "true")

    def test_an_anonymous_caller_is_refused(self):
        response = APIClient().get(URL)

        self.assertIn(response.status_code, (401, 403))
