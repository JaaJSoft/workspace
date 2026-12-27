"""E2E: a whole series edited from one of its later occurrences.

The form holds the dates of the occurrence that was clicked. Taken for those
of the series, they erased every occurrence before it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.common.tests.e2e.base import PlaywrightTestCase


class SeriesEditTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="planner")
        calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.first = datetime(2026, 7, 1, 10, tzinfo=UTC)
        self.series = Event(
            calendar=calendar,
            title="Standup",
            start=self.first,
            end=self.first + timedelta(hours=1),
            owner=self.user,
        )
        apply_rule(self.series, "RRULE:FREQ=WEEKLY;UNTIL=20260729T235959Z")
        self.series.save()
        self.login_as(self.user)

    def _days(self, title):
        cells = self.page.locator(".fc-daygrid-day", has_text=title)
        return cells.evaluate_all("cells => cells.map(cell => cell.dataset.date)")

    def test_a_new_title_keeps_the_earlier_occurrences(self):
        weeks = [f"2026-07-{day:02}" for day in (1, 8, 15, 22, 29)]
        page = self.page
        page.goto(f"{self.live_server_url}/calendar?view=month&date=2026-07-15")
        expect(page.locator(".fc-event", has_text="Standup")).to_have_count(5)
        self.assertEqual(self._days("Standup"), weeks)

        page.locator('[data-date="2026-07-15"] .fc-event').click()
        expect(page.locator('h2[x-text="form.title"]')).to_have_text("Standup")
        page.locator('[\\@click="openEditModal()"]').click()
        page.locator('input[x-model="form.title"]').fill("Retro")
        page.locator('input[x-model="form.title"]').press("Enter")
        page.get_by_role("button", name="All events in series").click()

        expect(page.locator(".fc-event", has_text="Retro")).to_have_count(5)
        self.assertEqual(self._days("Retro"), weeks)
        # The panel stays on the occurrence that was open.
        page.wait_for_function(
            "Alpine.$data(document.querySelector('[x-ref=calendarEl]')).form.start"
            " === '2026-07-15T10:00'"
        )
        self.series.refresh_from_db()
        self.assertEqual(self.series.start, self.first)
