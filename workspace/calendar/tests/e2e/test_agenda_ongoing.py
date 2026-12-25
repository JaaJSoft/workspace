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

    def test_the_skeleton_stays_until_what_is_under_way_is_read(self):
        """An empty list may be answered first: the agenda is not blank then."""
        now = timezone.now()
        self._event("Migration", now - timedelta(days=1), now + timedelta(hours=1))
        held = []
        self.login_as(self.user)
        # Only a reading with an end, which the list of the agenda has not.
        self.page.route("**/api/v1/events?*end=*", held.append)

        with self.page.expect_response(
            lambda r: "/api/v1/events?" in r.url and "end=" not in r.url
        ):
            self.page.goto(f"{self.live_server_url}/calendar?view=agenda")
        # Two frames: one for Alpine to render the answer, one to paint it.
        self.page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )

        skeleton = self.page.locator(".agenda-skeleton")
        self.assertEqual(skeleton.count(), 1)
        for route in held:
            route.continue_()
        expect(self.page.locator(".agenda-event-title-text")).to_have_text(
            ["Migration"]
        )
        expect(skeleton).to_have_count(0)

    def test_the_skeleton_leaves_its_place_to_the_error(self):
        held = []
        self.login_as(self.user)
        self.page.route("**/api/v1/events?*", lambda route: route.abort())
        # Never answered: the agenda is still loading when the list has failed.
        self.page.route("**/api/v1/events?*end=*", held.append)

        self.page.goto(f"{self.live_server_url}/calendar?view=agenda")

        expect(self.page.locator(".agenda-view inline-alert")).to_be_visible()
        expect(self.page.locator(".agenda-skeleton")).to_have_count(0)
