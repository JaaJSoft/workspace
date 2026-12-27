"""Tests for ``get_upcoming_for_user`` - dashboard "today" event widget.

The function should return events that are happening today AND not yet
finished. That covers three buckets:

* events still upcoming today (``start >= now`` AND ``start <= end_of_today``)
* events currently ongoing (``start <= now`` AND ``end >= now``)
* recurring occurrences matching either of the above
"""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from workspace.calendar.models import Calendar, Event, EventMember
from workspace.calendar.services import recurrence_rule
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.calendar.upcoming import get_upcoming_for_user
from workspace.common.tests.parameter_limit import sqlite_parameter_limit

from .listing import listed

User = get_user_model()


class GetUpcomingForUserTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="u", password="pass123")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.now = timezone.now().replace(hour=14, minute=0, second=0, microsecond=0)
        self.end_of_today = timezone.make_aware(
            timezone.datetime.combine(self.now.date(), time.max),
            timezone.get_current_timezone(),
        )

    def _make(self, title, start, end=None, **kwargs):
        return Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title=title,
            start=start,
            end=end,
            **kwargs,
        )

    # ── ongoing ────────────────────────────────────────────────────

    def test_ongoing_event_included(self):
        """Started 30min ago, ends in 1h - must appear."""
        self._make(
            "Ongoing meeting",
            start=self.now - timedelta(minutes=30),
            end=self.now + timedelta(hours=1),
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].title, "Ongoing meeting")

    def test_multiday_event_spanning_today_included(self):
        """Started yesterday, ends tomorrow - still ongoing today."""
        self._make(
            "Conference",
            start=self.now - timedelta(days=1),
            end=self.now + timedelta(days=1),
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)

    # ── upcoming today ─────────────────────────────────────────────

    def test_future_event_today_included(self):
        self._make(
            "Later today",
            start=self.now + timedelta(hours=2),
            end=self.now + timedelta(hours=3),
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)

    def test_event_without_end_in_future_included(self):
        self._make("Reminder", start=self.now + timedelta(hours=1), end=None)
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)

    # ── excluded ───────────────────────────────────────────────────

    def test_already_finished_today_excluded(self):
        """Started this morning, finished an hour ago - not relevant anymore."""
        self._make(
            "Done",
            start=self.now - timedelta(hours=3),
            end=self.now - timedelta(hours=1),
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(result, [])

    def test_event_without_end_in_past_excluded(self):
        self._make("Past reminder", start=self.now - timedelta(hours=1), end=None)
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(result, [])

    def test_event_starting_tomorrow_excluded(self):
        self._make(
            "Tomorrow",
            start=self.now + timedelta(days=1),
            end=self.now + timedelta(days=1, hours=1),
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(result, [])

    def test_cancelled_event_excluded(self):
        self._make(
            "Cancelled",
            start=self.now + timedelta(hours=1),
            end=self.now + timedelta(hours=2),
            is_cancelled=True,
        )
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(result, [])

    # ── all-day ────────────────────────────────────────────────────

    def test_all_day_event_today_included(self):
        """All-day event of today (start at 00:00, no end) must show all day."""
        start_of_today = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
        self._make("Holiday", start=start_of_today, end=None, all_day=True)
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].title, "Holiday")

    def test_all_day_event_yesterday_excluded(self):
        start_of_yesterday = self.now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=1)
        self._make("Yesterday", start=start_of_yesterday, end=None, all_day=True)
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(result, [])

    # ── recurring ──────────────────────────────────────────────────

    def test_recurring_ongoing_occurrence_included(self):
        """Daily event whose today's occurrence is in progress."""
        master_start = self.now.replace(hour=13, minute=30) - timedelta(days=7)
        master_end = master_start + timedelta(hours=1)  # 13:30→14:30 daily
        master = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Daily standup",
            start=master_start,
            end=master_end,
        )
        apply_rule(master, "RRULE:FREQ=DAILY")
        master.save()
        result = get_upcoming_for_user(self.user, self.now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].title, "Daily standup")

    def _daily(self, title):
        start = self.now.replace(hour=13, minute=30) - timedelta(days=7)
        master = Event(
            calendar=self.calendar,
            owner=self.user,
            title=title,
            start=start,
            end=start + timedelta(hours=1),
        )
        apply_rule(master, "RRULE:FREQ=DAILY")
        master.save()
        return master

    def test_more_recurring_series_than_the_parameter_limit(self):
        parameter_limit = 40
        for index in range(parameter_limit * 2):
            self._daily(f"Series {index}")
        cancelled = self._daily("Cancelled today")
        todays_occurrence = self.now.replace(hour=13, minute=30)
        self._make(
            "Cancelled today",
            start=todays_occurrence,
            end=todays_occurrence + timedelta(hours=1),
            recurrence_parent=cancelled,
            original_start=todays_occurrence,
            is_cancelled=True,
        )

        with sqlite_parameter_limit(parameter_limit):
            result = get_upcoming_for_user(self.user, self.now)

        self.assertEqual(len(result), parameter_limit * 2)
        self.assertNotIn("Cancelled today", [event.title for event in result])


class DeclinedInvitationTests(TestCase):
    """An answer to an invitation only counts for the person who gave it."""

    def setUp(self):
        self.now = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)
        self.alice, self.bob, self.carol = (
            User.objects.create_user(username=name, password="pass123")
            for name in ("alice", "bob", "carol")
        )
        self.calendar = Calendar.objects.create(name="Work", owner=self.alice)

    def _invite_bob_and_carol(self, event):
        for user, status in (
            (self.bob, EventMember.Status.ACCEPTED),
            (self.carol, EventMember.Status.DECLINED),
        ):
            EventMember.objects.create(event=event, user=user, status=status)

    def _titles(self, user):
        return [event.title for event in get_upcoming_for_user(user, self.now, UTC)]

    def _assert_only_carol_loses(self, title):
        self.assertEqual(self._titles(self.alice), [title])
        self.assertEqual(self._titles(self.bob), [title])
        self.assertEqual(self._titles(self.carol), [])

    def test_one_off_event_declined_by_another_invitee(self):
        event = Event.objects.create(
            calendar=self.calendar,
            owner=self.alice,
            title="Review",
            start=self.now + timedelta(hours=1),
            end=self.now + timedelta(hours=2),
        )
        self._invite_bob_and_carol(event)
        self._assert_only_carol_loses("Review")

    def test_series_declined_by_another_invitee(self):
        series = Event(
            calendar=self.calendar,
            owner=self.alice,
            title="Standup",
            start=self.now - timedelta(days=7) + timedelta(hours=1),
            end=self.now - timedelta(days=7) + timedelta(hours=2),
        )
        apply_rule(series, "RRULE:FREQ=DAILY")
        series.save()
        self._invite_bob_and_carol(series)
        self._assert_only_carol_loses("Standup")


class AllDayTimezoneWindowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tzu", password="pass123")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def tearDown(self):
        timezone.deactivate()

    def test_all_day_window_follows_user_local_day(self):
        timezone.activate("Europe/Paris")
        # 23:30 UTC on Jan 31 is 00:30 Feb 1 in Paris: the user's day is Feb 1.
        now = datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="yesterday all-day",
            start=datetime(2026, 1, 31, 0, 0, tzinfo=UTC),
            all_day=True,
        )
        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="today all-day",
            start=datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
            all_day=True,
        )
        titles = [e.title for e in get_upcoming_for_user(self.user, now)]
        self.assertIn("today all-day", titles)
        self.assertNotIn("yesterday all-day", titles)


class AgendaRecurrenceCacheTests(TestCase):
    """The agenda expands one series into many occurrences.

    describe() and to_simple_json() are pure functions of the rule text, so
    a series is serialized once and its occurrences reuse the answer -
    otherwise every occurrence on the page re-parses the same rule.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="agenda", password="pass123")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.start = timezone.now().replace(
            hour=9, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        event = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Standup",
            start=self.start,
            end=self.start + timedelta(minutes=15),
        )
        apply_rule(event, "RRULE:FREQ=DAILY")
        event.save()

    def test_derived_fields_are_not_recomputed_per_occurrence(self):
        # The serializer reads describe through the module, so this is the
        # binding it calls.
        with patch.object(
            recurrence_rule, "describe", wraps=recurrence_rule.describe
        ) as mock_describe:
            page = listed(self.user, timezone.now(), limit=10)
        self.assertGreater(len([e for e in page if e["title"] == "Standup"]), 1)
        # Once for the single master, not once per occurrence.
        self.assertEqual(mock_describe.call_count, 1)
