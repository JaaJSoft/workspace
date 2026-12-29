"""E2E: one occurrence of a series, opened by its address.

The occurrences of a series share its uuid, so the address names the slot too:
without it a refresh lands on the first date of the series, where neither
"This event only" nor "This and future events" has an occurrence to write.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.common.tests.e2e.base import PlaywrightTestCase

MONTH = "/calendar?view=month&date=2026-07-15"
FORM = "Alpine.$data(document.querySelector('[x-ref=calendarEl]')).form"


class OccurrenceLinkTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="planner")
        calendar = Calendar.objects.create(name="Work", owner=self.user)
        first = datetime(2026, 7, 1, 10, tzinfo=UTC)
        self.series = Event(
            calendar=calendar,
            title="Standup",
            start=first,
            end=first + timedelta(hours=1),
            owner=self.user,
        )
        apply_rule(self.series, "RRULE:FREQ=WEEKLY;UNTIL=20260729T235959Z")
        self.series.save()
        self.login_as(self.user)

    def _delete_button(self):
        return self.page.locator('[\\@click="deleteEvent()"]')

    def _choice(self, name):
        return self.page.locator("dialog.modal-open").get_by_role("button", name=name)

    def test_an_occurrence_is_deleted_alone_after_a_refresh(self):
        page = self.page
        page.goto(f"{self.live_server_url}{MONTH}")
        page.locator('[data-date="2026-07-15"] .fc-event').click()
        expect(page.locator('h2[x-text="form.title"]')).to_have_text("Standup")

        page.reload()
        page.wait_for_function(f"{FORM}.start === '2026-07-15T10:00'")
        self._delete_button().click()
        self._choice("This event only").click()

        expect(page.locator('[data-date="2026-07-15"] .fc-event')).to_have_count(0)
        expect(page.locator(".fc-event", has_text="Standup")).to_have_count(4)
        cancelled = self.series.exceptions.get()
        self.assertTrue(cancelled.is_cancelled)
        self.assertEqual(
            cancelled.original_start, datetime(2026, 7, 15, 10, tzinfo=UTC)
        )

    def test_a_series_opened_without_a_slot_is_only_written_whole(self):
        self.page.goto(f"{self.live_server_url}/calendar?event={self.series.pk}")
        self._delete_button().click()

        expect(self._choice("All events in series")).to_be_visible()
        expect(self._choice("This event only")).to_have_count(0)
        expect(self._choice("This and future events")).to_have_count(0)

    def test_a_cancelled_edit_starts_over_from_the_stored_event(self):
        page = self.page
        page.goto(f"{self.live_server_url}{MONTH}")
        page.locator('[data-date="2026-07-15"] .fc-event').click()
        edit = page.locator('[\\@click="openEditModal()"]')
        title = page.locator('input[x-model="form.title"]')
        start = page.locator('input[x-model="form.start"]')
        edit.click()
        title.fill("Retro")
        page.locator('[\\@change="toggleAllDay()"]').click()
        expect(start).to_have_value("2026-07-15")

        page.keyboard.press("Escape")

        expect(page.locator('h2[x-text="form.title"]')).to_have_text("Standup")
        edit.click()
        expect(title).to_have_value("Standup")
        expect(start).to_have_value("2026-07-15T10:00")
