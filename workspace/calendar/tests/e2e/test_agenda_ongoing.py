"""E2E: the agenda lists what is under way, not only what is still to start.

The agenda pages through the events starting from now on, so one that began
before and is not over takes a reading of its own. Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from playwright.sync_api import expect

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.timezones import all_day_label
from workspace.common.tests.e2e.base import PlaywrightTestCase


class AgendaOngoingTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="agenda-traveller")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def _event(self, title, start, end, all_day=False):
        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title=title,
            start=start,
            end=end,
            all_day=all_day,
        )

    def test_the_last_day_of_an_event_is_listed_under_today(self):
        now = timezone.now()
        today = all_day_label(now.date())
        day = timedelta(days=1)
        self._event("Trip", today - 2 * day, today + day, all_day=True)
        self._event("Trip over", today - 2 * day, today, all_day=True)
        self._event("Migration", now - day, now + timedelta(hours=1))
        self._event("Migration over", now - day, now - timedelta(minutes=1))
        self._event("Next week", now + 7 * day, now + 8 * day)

        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/calendar?view=agenda")

        titles = self.page.locator(".agenda-event-title-text")
        expect(titles).to_have_text(["Trip", "Migration", "Next week"])
        expect(
            self.page.locator(".agenda-day.is-today .agenda-event-title-text")
        ).to_have_text(["Trip", "Migration"])
