"""E2E: the month calendar of the journal.

A button unfolds it and the page remembers it open, a day with a note opens
it in one click, an empty day is offered and created
only on request, the keyboard reaches every day, and "today" is the day of the
user's configured zone, not the browser's.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import datetime

from django.core.cache import cache
from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.notes.services.journal import journal_entries
from workspace.notes.ui.views import _ensure_default_folders
from workspace.users.services.settings import set_setting

# 15:00 on the 28th in the browser (UTC) is already the 29th in Auckland.
BROWSER_NOW = datetime.datetime(2026, 11, 28, 15, 0, tzinfo=datetime.UTC)


class JournalCalendarTests(PlaywrightTestCase):
    CONTEXT_OPTIONS = {"timezone_id": "UTC", "locale": "en-US"}

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="journal-calendar")
        set_setting(self.user, "core", "timezone", "Pacific/Auckland")
        prefs, _ = _ensure_default_folders(self.user)
        self.journal = File.objects.get(uuid=prefs["journalFolderUuid"])
        # Unfolded, as the user left it: the button has a test of its own.
        set_setting(
            self.user, "notes", "preferences", {**prefs, "journalCalendar": True}
        )
        self.page.clock.set_fixed_time(BROWSER_NOW)
        self.login_as(self.user)
        self.title = self.page.locator('input[x-ref="noteTitle"]')

    def tearDown(self):
        super().tearDown()
        cache.clear()

    def _note(self, day):
        name = f"{day}.md"
        return File.objects.create(
            owner=self.user,
            parent=self.journal,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            type="markdown",
            content=ContentFile(f"# {day}\n".encode(), name=name),
        )

    def _open_journal(self):
        self.page.goto(f"{self.live_server_url}/notes?view=journal")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        # The journal opens on today's note, created if it was missing. The
        # editor mounts after the list, the slowest step of a page load.
        expect(self.title).to_have_value("2026-11-29", timeout=15_000)

    def _day(self, day):
        return self.page.locator(f'[data-day="{day}"]')

    def _days(self):
        return sorted(journal_entries(self.user).values_list("name", flat=True))

    def test_today_is_the_day_of_the_configured_zone(self):
        self._open_journal()

        expect(self.page.locator("#journal-calendar-title")).to_have_text(
            "November 2026"
        )
        expect(self.page.locator('[aria-current="date"]')).to_have_attribute(
            "data-day", "2026-11-29"
        )

    def test_a_day_with_a_note_opens_in_one_click(self):
        self._note("2026-11-12")
        self._open_journal()
        day = self._day("2026-11-12")
        expect(day).to_have_attribute(
            "aria-label", "Thursday, November 12, 2026, has a note"
        )

        day.click()

        expect(self.title).to_have_value("2026-11-12")
        expect(self.page.locator("td:has([data-day='2026-11-12'])")).to_have_attribute(
            "aria-selected", "true"
        )

    def test_a_day_of_another_month_is_reached_from_the_month_buttons(self):
        self._note("2026-09-03")
        self._open_journal()

        for _ in range(2):
            self.page.get_by_role("button", name="Previous month").click()
        expect(self.page.locator("#journal-calendar-title")).to_have_text(
            "September 2026"
        )
        self._day("2026-09-03").click()

        expect(self.title).to_have_value("2026-09-03")

    def test_an_empty_day_creates_nothing_until_asked(self):
        self._open_journal()
        before = self._days()

        self._day("2026-11-18").click()

        expect(
            self.page.get_by_text("No note for Wednesday, November 18.")
        ).to_be_visible()
        self.assertEqual(self._days(), before)

        self.page.get_by_role("button", name="Create note").click()

        expect(self.title).to_have_value("2026-11-18")
        self.assertEqual(self._days(), sorted([*before, "2026-11-18.md"]))
        expect(self._day("2026-11-18")).to_have_attribute(
            "aria-label", "Wednesday, November 18, 2026, has a note"
        )

    def test_the_keyboard_moves_between_days_and_opens_one(self):
        self._note("2026-11-21")
        self._open_journal()

        self._day("2026-11-29").focus()
        self.page.keyboard.press("ArrowUp")
        self.page.keyboard.press("ArrowLeft")
        expect(self._day("2026-11-21")).to_be_focused()
        self.page.keyboard.press("Enter")

        expect(self.title).to_have_value("2026-11-21")

    def test_the_button_unfolds_the_calendar_and_it_stays_open(self):
        set_setting(
            self.user,
            "notes",
            "preferences",
            {"journalFolderUuid": str(self.journal.uuid), "journalCalendar": False},
        )
        self._open_journal()
        toggle = self.page.get_by_role("button", name="Calendar")
        calendar = self.page.locator("#journal-calendar")
        expect(calendar).to_be_hidden()
        expect(toggle).to_have_attribute("aria-expanded", "false")

        with self.page.expect_response(
            lambda r: r.url.endswith("/api/v1/settings/notes/preferences")
        ) as saved:
            toggle.click()

        self.assertTrue(saved.value.ok)
        expect(calendar).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(self.page.locator('[aria-current="date"]')).to_have_attribute(
            "data-day", "2026-11-29"
        )
        self._open_journal()
        expect(calendar).to_be_visible()
