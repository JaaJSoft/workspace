from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.recurrence import (
    next_occurrences_after,
    occurrences_in_range,
)
from workspace.calendar.serializers import EventSerializer
from workspace.calendar.services.event_listing import occurrence_data
from workspace.calendar.services.recurrence_rule import MAX_ITERATIONS, apply_rule

from .listing import listed
from .test_calendar import CalendarTestMixin

User = get_user_model()


def _until(dt):
    """RFC 5545 UNTIL token for an aware datetime, in UTC."""
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


class OccurrencesInRangeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.cal = Calendar.objects.create(name="Test", owner=self.user)

    def _make_master(self, rule, start, end=None):
        event = Event(
            calendar=self.cal,
            owner=self.user,
            title="Recurring",
            start=start,
            end=end,
        )
        apply_rule(event, rule)
        event.save()
        return event

    def test_daily_recurrence(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=DAILY", now)
        range_start = now
        range_end = now + timedelta(days=3)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(len(occs), 3)

    def test_weekly_recurrence(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=WEEKLY", now)
        range_start = now
        range_end = now + timedelta(weeks=3)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(len(occs), 3)

    def test_monthly_recurrence(self):
        now = timezone.now().replace(day=1, hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=MONTHLY", now)
        range_start = now
        range_end = now + timedelta(days=90)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertGreaterEqual(len(occs), 3)

    def test_interval_respected(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=DAILY;INTERVAL=2", now)
        range_start = now
        range_end = now + timedelta(days=6)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(len(occs), 3)  # day 0, 2, 4

    def test_recurrence_end_respected(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        rec_end = now + timedelta(days=2)
        master = self._make_master(f"RRULE:FREQ=DAILY;UNTIL={_until(rec_end)}", now)
        range_start = now
        range_end = now + timedelta(days=10)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertLessEqual(len(occs), 3)

    def test_unparseable_rule_yields_nothing(self):
        now = timezone.now()
        master = self._make_master("RRULE:FREQ=DAILY", now)
        master.recurrence_rule = "bogus"
        with self.assertLogs("workspace.calendar.services.recurrence_rule", "WARNING"):
            occs = list(occurrences_in_range(master, now, now + timedelta(days=5)))
        self.assertEqual(occs, [])

    def test_event_with_duration_overlaps(self):
        """Events with end time: yield if occurrence end > range_start."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(hours=2)
        end = now + timedelta(hours=1)
        master = self._make_master("RRULE:FREQ=DAILY", start, end)
        range_start = now
        range_end = now + timedelta(days=1)
        occs = list(occurrences_in_range(master, range_start, range_end))
        # The first occurrence starts 2h before range_start but ends 1h after
        self.assertGreaterEqual(len(occs), 1)

    def test_past_occurrences_excluded(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(days=10)
        master = self._make_master("RRULE:FREQ=DAILY", start)
        range_start = now
        range_end = now + timedelta(days=2)
        occs = list(occurrences_in_range(master, range_start, range_end))
        for occ in occs:
            self.assertGreaterEqual(occ, range_start)

    def test_old_master_narrow_window_exact_occurrences(self):
        """A years-old daily master expanded over a narrow window yields
        exactly the in-window occurrences."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(days=730)
        master = self._make_master("RRULE:FREQ=DAILY", start)
        range_start = now
        range_end = now + timedelta(days=3)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(occs, [now, now + timedelta(days=1), now + timedelta(days=2)])

    def test_old_master_with_interval_keeps_series_phase(self):
        """The window jump must not re-anchor the series: occurrences of an
        every-3-days master stay aligned to the master's start."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        # 100 days ago; 100 % 3 == 1, so the next in-phase occurrence
        # after `now` is now + 2 days.
        start = now - timedelta(days=100)
        master = self._make_master("RRULE:FREQ=DAILY;INTERVAL=3", start)
        range_start = now
        range_end = now + timedelta(days=7)
        occs = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(occs, [now + timedelta(days=2), now + timedelta(days=5)])

    def test_occurrence_ending_exactly_at_range_start_excluded(self):
        """Overlap is strict: an occurrence ending exactly at range_start
        does not overlap the window."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(hours=2)
        master = self._make_master("RRULE:FREQ=DAILY", start, now)
        range_start = now
        range_end = now + timedelta(days=1)
        occs = list(occurrences_in_range(master, range_start, range_end))
        # Day 0 ends exactly at range_start (excluded); day 1 overlaps.
        self.assertEqual(occs, [start + timedelta(days=1)])

    def test_old_master_with_duration_overlap_at_window_edge(self):
        """An old master whose in-progress occurrence straddles range_start
        is still yielded after the window jump."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(days=365, hours=2)
        end = start + timedelta(hours=3)  # daily 3h event, straddles `now`
        master = self._make_master("RRULE:FREQ=DAILY", start, end)
        range_start = now
        range_end = now + timedelta(days=1)
        occs = list(occurrences_in_range(master, range_start, range_end))
        # The occurrence that started 2h ago (ends in 1h) plus tomorrow's
        # occurrence starting at now+22h, which is inside the window.
        self.assertEqual(
            occs,
            [now - timedelta(hours=2), now + timedelta(hours=22)],
        )

    def test_occurrence_starting_at_range_start_included(self):
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        start = now - timedelta(days=5)
        master = self._make_master("RRULE:FREQ=DAILY", start)
        occs = list(occurrences_in_range(master, now, now + timedelta(days=1)))
        self.assertEqual(occs, [now])

    def test_dense_rule_is_capped_and_returns_promptly(self):
        """A hostile FREQ=SECONDLY rule with no UNTIL/COUNT must not be
        walked forever: MAX_ITERATIONS bounds the work regardless of how
        wide the window is, so a feed-supplied dense rule degrades to a
        truncated series instead of hanging the request."""
        now = timezone.now().replace(microsecond=0)
        master = self._make_master("RRULE:FREQ=SECONDLY", now)
        with self.assertLogs("workspace.calendar.recurrence", "WARNING"):
            occs = list(occurrences_in_range(master, now, now + timedelta(days=365)))
        # Structural rather than timed: the cap firing IS the bound, and a
        # wall-clock assertion only adds flakiness on a loaded CI runner.
        self.assertEqual(len(occs), MAX_ITERATIONS)

    def test_count_rule_is_not_reanchored_past_its_true_end(self):
        """A DAILY;COUNT rule must never be re-anchored: the optimization
        would walk COUNT occurrences from the moved dtstart, fabricating
        occurrences past the series' real (much earlier) end."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        # Old enough that the anchor optimization would kick in if the
        # COUNT rule were (wrongly) treated as simple stepping.
        start = now - timedelta(days=1000)
        master = self._make_master("RRULE:FREQ=DAILY;COUNT=5", start)
        occs = list(occurrences_in_range(master, now, now + timedelta(days=3650)))
        self.assertEqual(occs, [])

    def test_old_hourly_master_reaches_the_window(self):
        """Regression: before sub-day anchoring, an HOURLY master older
        than MAX_ITERATIONS hours spent its whole skip budget walking its
        own past and never reached the window at all, returning nothing -
        permanently, since the gap only grows."""
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        start = now - timedelta(hours=MAX_ITERATIONS + 500)
        master = self._make_master("RRULE:FREQ=HOURLY", start)
        occs = list(occurrences_in_range(master, now, now + timedelta(hours=3)))
        self.assertEqual(
            occs, [now, now + timedelta(hours=1), now + timedelta(hours=2)]
        )

    def test_old_by_qualified_master_reaches_the_window(self):
        """A BY-qualified rule cannot be anchored at all, so this exercises
        the skip budget rather than the anchor: 20 years of MO/WE/FR
        candidates (~3,100) fit comfortably inside MAX_ITERATIONS, so the
        real occurrences in the window are still returned."""
        now = timezone.now().replace(hour=9, minute=0, second=0, microsecond=0)
        start = now - timedelta(days=365 * 20)
        master = self._make_master("RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR", start)
        occs = list(occurrences_in_range(master, now, now + timedelta(days=7)))
        self.assertGreater(len(occs), 0)
        for occ in occs:
            self.assertGreaterEqual(occ, now)
            self.assertIn(occ.weekday(), (0, 2, 4))  # Mon, Wed, Fri


class OccurrenceDataTests(TestCase):
    """An occurrence the rule gives reads as its series, at its slot."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.cal = Calendar.objects.create(name="Test", owner=self.user)

    def _master(self, **kwargs):
        event = Event(calendar=self.cal, owner=self.user, **kwargs)
        apply_rule(event, "RRULE:FREQ=DAILY")
        event.save()
        return event

    def _occurrence(self, master, start):
        series = EventSerializer(master, context={"viewer": self.user}).data
        return occurrence_data(series, master, start)

    def test_names_its_series_and_its_slot(self):
        now = timezone.now()
        master = self._master(title="Meeting", start=now, end=now + timedelta(hours=1))
        occ = self._occurrence(master, now + timedelta(days=1))
        self.assertEqual(occ["title"], "Meeting")
        self.assertTrue(occ["is_recurring"])
        self.assertFalse(occ["is_exception"])
        self.assertEqual(occ["uuid"], str(master.uuid))
        self.assertEqual(
            datetime.fromisoformat(occ["original_start"]), now + timedelta(days=1)
        )

    def test_computes_end_from_duration(self):
        now = timezone.now()
        master = self._master(title="Meeting", start=now, end=now + timedelta(hours=2))
        occ_start = now + timedelta(days=1)
        occ = self._occurrence(master, occ_start)
        self.assertEqual(
            datetime.fromisoformat(occ["end"]), occ_start + timedelta(hours=2)
        )

    def test_end_is_none_when_no_master_end(self):
        now = timezone.now()
        master = self._master(title="All day", start=now, end=None)
        occ = self._occurrence(master, now)
        self.assertIsNone(occ["end"])


class NextOccurrencesAfterTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="bob", password="pass")
        self.cal = Calendar.objects.create(name="Test", owner=self.user)

    def _make_master(self, rule, start, end=None):
        event = Event(
            calendar=self.cal,
            owner=self.user,
            title="Recurring",
            start=start,
            end=end,
        )
        apply_rule(event, rule)
        event.save()
        return event

    def test_future_master_yields_limit_occurrences(self):
        """Weekly master starting tomorrow → first 20 occurrences."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=WEEKLY", now + timedelta(days=1))
        occs = list(next_occurrences_after(master, after=now, limit=20))
        self.assertEqual(len(occs), 20)
        # First is tomorrow, then weekly
        self.assertEqual(occs[0], now + timedelta(days=1))
        self.assertEqual(occs[1], now + timedelta(days=8))

    def test_past_master_skips_past_occurrences(self):
        """Master starting 1 year ago → occurrences are all >= after."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=WEEKLY", now - timedelta(days=365))
        occs = list(next_occurrences_after(master, after=now, limit=20))
        self.assertEqual(len(occs), 20)
        for occ in occs:
            self.assertGreaterEqual(occ, now)

    def test_past_master_keeps_series_phase(self):
        """Skipping past occurrences must not re-anchor the series."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        # 100 days ago, every 3 days; 100 % 3 == 1, so the next in-phase
        # occurrence at or after `now` is now + 2 days.
        master = self._make_master(
            "RRULE:FREQ=DAILY;INTERVAL=3", now - timedelta(days=100)
        )
        occs = list(next_occurrences_after(master, after=now, limit=3))
        self.assertEqual(
            occs,
            [
                now + timedelta(days=2),
                now + timedelta(days=5),
                now + timedelta(days=8),
            ],
        )

    def test_past_master_occurrence_exactly_at_after_included(self):
        """`after` is inclusive: an in-phase occurrence at `after` is yielded."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=DAILY", now - timedelta(days=30))
        occs = list(next_occurrences_after(master, after=now, limit=2))
        self.assertEqual(occs, [now, now + timedelta(days=1)])

    def test_limit_respected(self):
        """limit=5 → exactly 5 occurrences."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=DAILY", now)
        occs = list(next_occurrences_after(master, after=now, limit=5))
        self.assertEqual(len(occs), 5)

    def test_recurrence_end_stops_iteration(self):
        """Weekly master with recurrence_end exactly at week 3 → 4 occurrences
        (weeks 0, 1, 2, 3) because dateutil.rrule treats `until` as inclusive."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master(
            f"RRULE:FREQ=WEEKLY;UNTIL={_until(now + timedelta(weeks=3))}", now
        )
        occs = list(next_occurrences_after(master, after=now, limit=20))
        self.assertEqual(len(occs), 4)  # weeks 0, 1, 2, 3

    def test_interval_respected(self):
        """Bi-weekly master → 14-day stride."""
        now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        master = self._make_master("RRULE:FREQ=WEEKLY;INTERVAL=2", now)
        occs = list(next_occurrences_after(master, after=now, limit=3))
        self.assertEqual(len(occs), 3)
        self.assertEqual(occs[1] - occs[0], timedelta(days=14))
        self.assertEqual(occs[2] - occs[1], timedelta(days=14))

    def test_non_recurring_master_yields_nothing(self):
        """Non-recurring Event passed in → generator yields nothing."""
        now = timezone.now()
        master = Event.objects.create(
            calendar=self.cal,
            owner=self.user,
            title="One-off",
            start=now,
            end=now + timedelta(hours=1),
        )
        occs = list(next_occurrences_after(master, after=now, limit=20))
        self.assertEqual(occs, [])


# ---------- Recurrence ----------


class RecurrenceCreateTests(CalendarTestMixin, APITestCase):
    """Tests for creating recurring events."""

    url = "/api/v1/events"

    def _event_data(self, **overrides):
        data = {
            "calendar": str(self.calendar.uuid),
            "title": "Weekly Standup",
            "start": (timezone.now() + timedelta(days=1)).isoformat(),
            "end": (timezone.now() + timedelta(days=1, hours=1)).isoformat(),
            "recurrence_rule": "RRULE:FREQ=WEEKLY",
        }
        data.update(overrides)
        return data

    def test_create_recurring_event(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.post(self.url, self._event_data(), format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(resp.data["is_recurring"])
        event = Event.objects.get(title="Weekly Standup")
        self.assertEqual(event.recurrence_rule, "RRULE:FREQ=WEEKLY")

    def test_created_recurring_event_expands_to_a_later_occurrence(self):
        # Asserting on is_recurring alone doesn't exercise the list
        # endpoint's expansion - only a window landing on a LATER occurrence,
        # not the row's own start, proves the event was actually filed into
        # the recurring bucket and expanded from there.
        self.client.force_authenticate(self.owner)
        start = timezone.now() + timedelta(days=1)
        resp = self.client.post(
            self.url,
            self._event_data(
                start=start.isoformat(),
                end=(start + timedelta(hours=1)).isoformat(),
            ),
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        params = {
            "start": (start + timedelta(weeks=2)).isoformat(),
            "end": (start + timedelta(weeks=3)).isoformat(),
        }
        list_resp = self.client.get(self.url, params)
        titles = [e["title"] for e in list_resp.data if e.get("is_recurring")]
        self.assertIn("Weekly Standup", titles)

    def test_create_non_recurring_unchanged(self):
        self.client.force_authenticate(self.owner)
        data = {
            "calendar": str(self.calendar.uuid),
            "title": "One-off Event",
            "start": (timezone.now() + timedelta(days=2)).isoformat(),
            "end": (timezone.now() + timedelta(days=2, hours=1)).isoformat(),
        }
        resp = self.client.post(self.url, data, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["recurrence_rule"], "")
        self.assertFalse(resp.data["is_recurring"])


class RecurrenceExpansionTests(CalendarTestMixin, APITestCase):
    """Tests for recurring event expansion in GET list."""

    url = "/api/v1/events"

    def _create_recurring(
        self,
        freq="weekly",
        interval=1,
        start_offset=0,
        end_offset=None,
        recurrence_end=None,
        now=None,
    ):
        base = now if now is not None else timezone.now()
        start = base + timedelta(days=start_offset)
        event = Event(
            calendar=self.calendar,
            title="Recurring",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
        )
        rule = f"RRULE:FREQ={freq.upper()}"
        if interval != 1:
            rule += f";INTERVAL={interval}"
        if recurrence_end:
            rule += f";UNTIL={_until(recurrence_end)}"
        apply_rule(event, rule)
        event.save()
        return event

    def test_weekly_event_expands(self):
        now = timezone.now()
        self._create_recurring(freq="weekly", start_offset=0, now=now)
        self.client.force_authenticate(self.owner)
        params = {
            "start": now.isoformat(),
            "end": (now + timedelta(days=28)).isoformat(),
        }
        resp = self.client.get(self.url, params)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        recurring = [e for e in resp.data if e.get("is_recurring")]
        self.assertGreaterEqual(len(recurring), 4)

    def test_recurring_with_end_date(self):
        now = timezone.now()
        recurrence_end = now + timedelta(days=14)
        self._create_recurring(
            freq="weekly", start_offset=0, recurrence_end=recurrence_end, now=now
        )
        self.client.force_authenticate(self.owner)
        params = {
            "start": now.isoformat(),
            "end": (now + timedelta(days=60)).isoformat(),
        }
        resp = self.client.get(self.url, params)
        recurring = [e for e in resp.data if e.get("is_recurring")]
        self.assertLessEqual(len(recurring), 3)

    def test_daily_with_interval(self):
        now = timezone.now()
        self._create_recurring(freq="daily", interval=2, start_offset=0, now=now)
        self.client.force_authenticate(self.owner)
        params = {
            "start": now.isoformat(),
            "end": (now + timedelta(days=10)).isoformat(),
        }
        resp = self.client.get(self.url, params)
        recurring = [e for e in resp.data if e.get("is_recurring")]
        # Every 2 days over 10 days = 5 or 6 occurrences
        self.assertGreaterEqual(len(recurring), 5)
        self.assertLessEqual(len(recurring), 6)

    def test_cancelled_series_is_not_expanded(self):
        """An ICS CANCEL for the whole series flags the master; none of its
        occurrences is drawn, like a cancelled one-off event."""
        now = timezone.now()
        cancelled = self._create_recurring(freq="daily", start_offset=0, now=now)
        Event.objects.filter(pk=cancelled.pk).update(is_cancelled=True)
        kept = self._create_recurring(freq="weekly", start_offset=0, now=now)
        self.client.force_authenticate(self.owner)
        params = {
            "start": now.isoformat(),
            "end": (now + timedelta(days=14)).isoformat(),
        }
        resp = self.client.get(self.url, params)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        series = {e["uuid"] for e in resp.data}
        self.assertNotIn(str(cancelled.uuid), series)
        self.assertIn(str(kept.uuid), series)

    def test_an_occurrence_names_its_series_and_its_slot(self):
        master = self._create_recurring(freq="weekly", start_offset=0)
        self.client.force_authenticate(self.owner)
        params = {
            "start": timezone.now().isoformat(),
            "end": (timezone.now() + timedelta(days=14)).isoformat(),
        }
        resp = self.client.get(self.url, params)
        recurring = [e for e in resp.data if e.get("is_recurring")]
        self.assertGreater(len(recurring), 0)
        for occ in recurring:
            self.assertEqual(occ["uuid"], str(master.uuid))
            self.assertEqual(occ["original_start"], occ["start"])
        self.assertEqual(
            len({occ["original_start"] for occ in recurring}), len(recurring)
        )


class RecurrenceExceptionTests(CalendarTestMixin, APITestCase):
    """Tests for scope-aware edit and delete of recurring events."""

    def _create_weekly(self):
        start = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        event = Event(
            calendar=self.calendar,
            title="Weekly",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(event, "RRULE:FREQ=WEEKLY;INTERVAL=1")
        event.save()
        return event

    def url(self, event_id):
        return f"/api/v1/events/{event_id}"

    def test_delete_this_creates_cancelled_exception(self):
        master = self._create_weekly()
        occ_start = (master.start + timedelta(weeks=1)).isoformat()
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(
            self.url(master.uuid),
            query_params={"occurrences": "this", "original_start": occ_start},
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        exc = Event.objects.filter(recurrence_parent=master, is_cancelled=True)
        self.assertEqual(exc.count(), 1)

    def test_delete_future_truncates_master(self):
        master = self._create_weekly()
        occ_start = (master.start + timedelta(weeks=2)).isoformat()
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(
            self.url(master.uuid),
            query_params={"occurrences": "future", "original_start": occ_start},
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        master.refresh_from_db()
        self.assertIn("UNTIL=", master.recurrence_rule)

    def test_delete_all_deletes_everything(self):
        master = self._create_weekly()
        master_id = master.uuid
        # Create an exception
        Event.objects.create(
            calendar=self.calendar,
            title="Exception",
            start=master.start + timedelta(weeks=1),
            owner=self.owner,
            recurrence_parent=master,
            original_start=master.start + timedelta(weeks=1),
        )
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(
            self.url(master_id), query_params={"occurrences": "all"}
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Event.objects.filter(uuid=master_id).exists())
        self.assertFalse(Event.objects.filter(recurrence_parent_id=master_id).exists())

    def test_delete_without_saying_which_occurrences_keeps_the_series(self):
        master = self._create_weekly()
        Event.objects.create(
            calendar=self.calendar,
            title="Exception",
            start=master.start + timedelta(weeks=1),
            owner=self.owner,
            recurrence_parent=master,
            original_start=master.start + timedelta(weeks=1),
        )
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(self.url(master.uuid))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("occurrences", resp.data)
        self.assertTrue(Event.objects.filter(uuid=master.uuid).exists())
        self.assertEqual(Event.objects.filter(recurrence_parent=master).count(), 1)

    def test_edit_without_saying_which_occurrences_changes_nothing(self):
        master = self._create_weekly()
        self.client.force_authenticate(self.owner)
        resp = self.client.patch(
            self.url(master.uuid), {"title": "Renamed"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("occurrences", resp.data)
        master.refresh_from_db()
        self.assertEqual(master.title, "Weekly")

    def test_one_occurrence_needs_its_slot(self):
        master = self._create_weekly()
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(
            self.url(master.uuid), query_params={"occurrences": "this"}
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("original_start", resp.data)
        self.assertFalse(Event.objects.filter(recurrence_parent=master).exists())

    def test_edit_this_creates_exception(self):
        master = self._create_weekly()
        occ_start = (master.start + timedelta(weeks=1)).isoformat()
        self.client.force_authenticate(self.owner)
        resp = self.client.patch(
            self.url(master.uuid),
            {"title": "Modified"},
            format="json",
            query_params={"occurrences": "this", "original_start": occ_start},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        exc = Event.objects.filter(recurrence_parent=master)
        self.assertEqual(exc.count(), 1)
        self.assertEqual(exc.first().title, "Modified")
        # The occurrence keeps the name it had before it was changed.
        self.assertEqual(resp.data["uuid"], str(master.uuid))
        self.assertEqual(
            datetime.fromisoformat(resp.data["original_start"]),
            master.start + timedelta(weeks=1),
        )
        self.assertTrue(resp.data["is_exception"])

    def test_edit_future_creates_new_master(self):
        master = self._create_weekly()
        occ_start = (master.start + timedelta(weeks=2)).isoformat()
        self.client.force_authenticate(self.owner)
        resp = self.client.patch(
            self.url(master.uuid),
            {"title": "Future Series"},
            format="json",
            query_params={"occurrences": "future", "original_start": occ_start},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        master.refresh_from_db()
        self.assertIn("UNTIL=", master.recurrence_rule)
        self.assertEqual(resp.data["title"], "Future Series")
        self.assertTrue(resp.data["is_recurring"])

    def test_edit_all_updates_master(self):
        master = self._create_weekly()
        self.client.force_authenticate(self.owner)
        resp = self.client.patch(
            self.url(master.uuid),
            {"title": "Updated Series"},
            format="json",
            query_params={"occurrences": "all"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        master.refresh_from_db()
        self.assertEqual(master.title, "Updated Series")

    def test_cancelled_occurrence_not_in_expansion(self):
        master = self._create_weekly()
        occ_start = master.start + timedelta(weeks=1)
        Event.objects.create(
            calendar=self.calendar,
            title="Cancelled",
            start=occ_start,
            owner=self.owner,
            recurrence_parent=master,
            original_start=occ_start,
            is_cancelled=True,
        )
        self.client.force_authenticate(self.owner)
        params = {
            "start": timezone.now().isoformat(),
            "end": (timezone.now() + timedelta(days=21)).isoformat(),
        }
        resp = self.client.get("/api/v1/events", params)
        recurring = [e for e in resp.data if e.get("is_recurring")]
        starts = [datetime.fromisoformat(e["original_start"]) for e in recurring]
        self.assertTrue(starts)
        self.assertNotIn(occ_start, starts)

    def test_modified_occurrence_in_expansion(self):
        master = self._create_weekly()
        occ_start = master.start + timedelta(weeks=1)
        Event.objects.create(
            calendar=self.calendar,
            title="Special Meeting",
            start=occ_start,
            end=occ_start + timedelta(hours=2),
            owner=self.owner,
            recurrence_parent=master,
            original_start=occ_start,
        )
        self.client.force_authenticate(self.owner)
        params = {
            "start": timezone.now().isoformat(),
            "end": (timezone.now() + timedelta(days=21)).isoformat(),
        }
        resp = self.client.get("/api/v1/events", params)
        titles = [e["title"] for e in resp.data if e.get("is_recurring")]
        self.assertIn("Special Meeting", titles)


class SeriesWriteQueryCountTests(CalendarTestMixin, APITestCase):
    """A write that removes a series' exceptions costs the same whatever their
    number: each one deleted must not stamp the series again."""

    START = datetime(2026, 3, 2, 10, tzinfo=UTC)

    def _series(self, exceptions):
        master = Event(
            calendar=self.calendar,
            title="Weekly",
            start=self.START,
            end=self.START + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(master, "RRULE:FREQ=WEEKLY")
        master.save()
        for week in range(1, exceptions + 1):
            slot = self.START + timedelta(weeks=week)
            Event.objects.create(
                calendar=self.calendar,
                title=f"Moved {week}",
                start=slot + timedelta(hours=2),
                owner=self.owner,
                recurrence_parent=master,
                original_start=slot,
            )
        return master

    def _queries(self, method, exceptions, occurrences, body=None):
        master = self._series(exceptions)
        params = {"occurrences": occurrences}
        if occurrences != "all":
            params["original_start"] = (self.START + timedelta(weeks=1)).isoformat()
        self.client.force_authenticate(self.owner)
        with CaptureQueriesContext(connection) as captured:
            resp = getattr(self.client, method)(
                f"/api/v1/events/{master.uuid}",
                body,
                format="json",
                query_params=params,
            )
        self.assertIn(resp.status_code, (200, 204), resp.content)
        self.assertFalse(
            Event.objects.filter(
                recurrence_parent=master, original_start__gt=self.START
            ).exists()
        )
        return len(captured)

    def _compare(self, method, occurrences, body=None):
        # The first request of a run also records the user's presence.
        self._queries(method, 1, occurrences, body)
        self.assertEqual(
            self._queries(method, 6, occurrences, body),
            self._queries(method, 3, occurrences, body),
        )

    def test_deleting_a_series_costs_the_same_whatever_its_exceptions(self):
        self._compare("delete", "all")

    def test_deleting_the_following_occurrences_costs_the_same_whatever_they_hold(
        self,
    ):
        self._compare("delete", "future")

    def test_editing_the_following_occurrences_costs_the_same_whatever_they_hold(
        self,
    ):
        self._compare("patch", "future", {"title": "From now on"})


class MovedOccurrenceTests(CalendarTestMixin, APITestCase):
    """The grid draws a moved occurrence at its new time, not its old slot."""

    MONDAY = datetime(2026, 3, 2, 10, tzinfo=UTC)

    def _series(self, rule):
        master = Event(
            calendar=self.calendar,
            title="Weekly",
            start=self.MONDAY,
            end=self.MONDAY + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(master, rule)
        master.save()
        return master

    def _move(self, master, original_start, start):
        Event.objects.create(
            calendar=self.calendar,
            title="Moved",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
            recurrence_parent=master,
            original_start=original_start,
        )

    def _titles(self, range_start, range_end):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(
            "/api/v1/events",
            {"start": range_start.isoformat(), "end": range_end.isoformat()},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return [e["title"] for e in resp.data]

    def test_an_occurrence_moved_into_the_range_is_drawn_there(self):
        master = self._series("RRULE:FREQ=WEEKLY")
        self._move(
            master, self.MONDAY + timedelta(weeks=2), self.MONDAY + timedelta(days=2)
        )
        first_week = self._titles(self.MONDAY, self.MONDAY + timedelta(weeks=1))
        self.assertEqual(sorted(first_week), ["Moved", "Weekly"])
        third_week = self._titles(
            self.MONDAY + timedelta(weeks=2), self.MONDAY + timedelta(weeks=3)
        )
        self.assertEqual(third_week, [])

    def test_the_last_occurrence_moved_past_the_end_of_the_rule_is_drawn(self):
        master = self._series("RRULE:FREQ=WEEKLY;COUNT=2")
        self._move(
            master, self.MONDAY + timedelta(weeks=1), self.MONDAY + timedelta(days=10)
        )
        later = self._titles(
            self.MONDAY + timedelta(days=9), self.MONDAY + timedelta(days=12)
        )
        self.assertEqual(later, ["Moved"])


class RecurrenceServiceTests(CalendarTestMixin, TestCase):
    """Unit tests for the recurrence expansion service."""

    def _create_weekly(self):
        start = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        event = Event(
            calendar=self.calendar,
            title="Weekly",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(event, "RRULE:FREQ=WEEKLY")
        event.save()
        return event

    def test_occurrences_in_range_weekly(self):
        master = self._create_weekly()
        range_start = master.start
        range_end = master.start + timedelta(days=28)
        dates = list(occurrences_in_range(master, range_start, range_end))
        self.assertEqual(len(dates), 4)

    def test_expand_with_cancelled_exception(self):
        master = self._create_weekly()
        occ_start = master.start + timedelta(weeks=1)
        Event.objects.create(
            calendar=self.calendar,
            title="Cancelled",
            start=occ_start,
            owner=self.owner,
            recurrence_parent=master,
            original_start=occ_start,
            is_cancelled=True,
        )
        range_start = master.start
        range_end = master.start + timedelta(days=21)
        result = listed(self.owner, range_start, range_end)
        starts = [
            datetime.fromisoformat(r["original_start"])
            for r in result
            if r["uuid"] == str(master.uuid)
        ]
        self.assertEqual(starts, [master.start, master.start + timedelta(weeks=2)])

    def test_expand_with_modified_exception(self):
        master = self._create_weekly()
        occ_start = master.start + timedelta(weeks=1)
        Event.objects.create(
            calendar=self.calendar,
            title="Modified Meeting",
            start=occ_start,
            end=occ_start + timedelta(hours=2),
            owner=self.owner,
            recurrence_parent=master,
            original_start=occ_start,
        )
        range_start = master.start
        range_end = master.start + timedelta(days=21)
        result = listed(self.owner, range_start, range_end)
        titles = [r["title"] for r in result]
        self.assertIn("Modified Meeting", titles)


class WallClockExpansionTests(TestCase):
    """Series with Event.timezone keep their local wall clock across DST.

    Europe/Paris switches to summer time on Sunday 2026-03-29 02:00:
    09:00 local is 08:00Z before the change and 07:00Z after it.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="wc", password="p")
        self.cal = Calendar.objects.create(name="W", owner=self.user)

    def _master(
        self, tz="Europe/Paris", freq="daily", start=None, interval=1, **kwargs
    ):
        dtstart = start or datetime(2026, 3, 27, 8, 0, tzinfo=UTC)  # 09:00 Paris
        event = Event(
            calendar=self.cal,
            owner=self.user,
            title="Standup",
            start=dtstart,
            end=dtstart + timedelta(hours=1),
            timezone=tz,
            **kwargs,
        )
        rule = f"RRULE:FREQ={freq.upper()}"
        if interval != 1:
            rule += f";INTERVAL={interval}"
        apply_rule(event, rule)
        event.save()
        return event

    def _expand(self, master, start, end):
        return list(occurrences_in_range(master, start, end))

    def test_daily_series_keeps_wall_clock_across_dst(self):
        master = self._master()
        occs = self._expand(
            master,
            datetime(2026, 3, 27, 0, 0, tzinfo=UTC),
            datetime(2026, 3, 31, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(
            [o.astimezone(UTC).isoformat() for o in occs],
            [
                "2026-03-27T08:00:00+00:00",
                "2026-03-28T08:00:00+00:00",
                "2026-03-29T07:00:00+00:00",
                "2026-03-30T07:00:00+00:00",
            ],
        )

    def test_occurrences_are_utc_instants(self):
        master = self._master()
        occs = self._expand(
            master,
            datetime(2026, 3, 29, 0, 0, tzinfo=UTC),
            datetime(2026, 3, 30, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(len(occs), 1)
        self.assertEqual(occs[0].utcoffset(), timedelta(0))

    def test_empty_timezone_keeps_legacy_fixed_step(self):
        master = self._master(tz="")
        occs = self._expand(
            master,
            datetime(2026, 3, 27, 0, 0, tzinfo=UTC),
            datetime(2026, 3, 31, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(
            [o.isoformat() for o in occs],
            [
                "2026-03-27T08:00:00+00:00",
                "2026-03-28T08:00:00+00:00",
                "2026-03-29T08:00:00+00:00",
                "2026-03-30T08:00:00+00:00",
            ],
        )

    def test_old_master_anchor_keeps_wall_clock(self):
        # Master a year before the window: exercises the fast-forward anchor.
        master = self._master(start=datetime(2025, 3, 27, 8, 0, tzinfo=UTC))
        occs = self._expand(
            master,
            datetime(2026, 3, 29, 0, 0, tzinfo=UTC),
            datetime(2026, 3, 31, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(
            [o.astimezone(UTC).isoformat() for o in occs],
            ["2026-03-29T07:00:00+00:00", "2026-03-30T07:00:00+00:00"],
        )

    def test_old_hourly_master_anchor_matches_unanchored_across_dst(self):
        """HOURLY at INTERVAL == 1 anchoring under a wall-clock zone must
        reproduce exactly the same stream a fresh (unanchored) series on the
        same phase produces, including across the spring-forward transition
        - proving the sub-day anchoring optimization safe for HOURLY at
        INTERVAL == 1 under a zone. This does not cover any other interval -
        see test_old_hourly_interval_master_matches_its_own_true_walk for
        why the anchor is deliberately not attempted at other intervals."""
        window_start = datetime(2026, 3, 28, 12, 0, tzinfo=UTC)
        window_end = datetime(2026, 3, 30, 12, 0, tzinfo=UTC)

        # dtstart == window floor: _anchored_dtstart's `dtstart < floor`
        # guard is false, so this master is never actually anchored - a
        # genuine unanchored ground truth to compare against.
        recent = self._master(freq="hourly", start=window_start - timedelta(hours=1))
        # Old enough to trigger the anchor optimization for real.
        old = self._master(freq="hourly", start=window_start - timedelta(days=2000))

        recent_occs = self._expand(recent, window_start, window_end)
        old_occs = self._expand(old, window_start, window_end)

        # 49 hourly ticks over 2 days with one spring-forward hour skipped.
        self.assertEqual(len(recent_occs), 49)
        self.assertEqual(recent_occs, old_occs)

    def test_old_hourly_interval_master_matches_its_own_true_walk(self):
        """Zoned HOURLY with INTERVAL > 1 must not use the absolute-time
        anchor jump at all - _anchored_dtstart gates it on interval == 1
        precisely because comparing an anchored dtstart against an
        unrelated master is not a valid correctness check once INTERVAL > 1
        (two masters starting at different phases are not expected to
        agree; that is ordinary modular arithmetic, not a bug). The only
        valid ground truth is the SAME master's own unmodified walk, so this
        compares occurrences_in_range's anchored result against a direct
        parse() call seeded with the master's true (unmodified) start."""
        from workspace.calendar.services.recurrence_rule import parse

        old = self._master(
            freq="hourly", interval=7, start=datetime(2019, 6, 1, 6, 0, tzinfo=UTC)
        )
        window_start = datetime(2026, 3, 27, 0, 0, tzinfo=UTC)
        window_end = window_start + timedelta(hours=8)

        true_rule = parse(old.recurrence_rule, old.start, ZoneInfo("Europe/Paris"))
        expected = []
        for dt in true_rule:
            if dt >= window_end:
                break
            if dt >= window_start:
                expected.append(dt.astimezone(UTC))

        self.assertEqual(self._expand(old, window_start, window_end), expected)

    def test_weekly_series_keeps_wall_clock_across_dst(self):
        master = self._master(freq="weekly")
        occs = self._expand(
            master,
            datetime(2026, 3, 27, 0, 0, tzinfo=UTC),
            datetime(2026, 4, 11, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(
            [o.astimezone(UTC).isoformat() for o in occs],
            [
                "2026-03-27T08:00:00+00:00",
                "2026-04-03T07:00:00+00:00",
                "2026-04-10T07:00:00+00:00",
            ],
        )

    def test_next_occurrences_after_crosses_dst(self):
        master = self._master()
        occs = list(
            next_occurrences_after(master, datetime(2026, 3, 28, 12, 0, tzinfo=UTC), 2)
        )
        self.assertEqual(
            [o.astimezone(UTC).isoformat() for o in occs],
            ["2026-03-29T07:00:00+00:00", "2026-03-30T07:00:00+00:00"],
        )

    def test_exception_matches_post_dst_occurrence(self):
        master = self._master()
        Event.objects.create(
            calendar=self.cal,
            owner=self.user,
            title="Standup (moved)",
            start=datetime(2026, 3, 29, 9, 0, tzinfo=UTC),
            recurrence_parent=master,
            original_start=datetime(2026, 3, 29, 7, 0, tzinfo=UTC),
        )
        occs = listed(
            self.user,
            datetime(2026, 3, 29, 0, 0, tzinfo=UTC),
            datetime(2026, 3, 30, 0, 0, tzinfo=UTC),
        )
        self.assertEqual(len(occs), 1)
        self.assertTrue(occs[0]["is_exception"])
        self.assertEqual(occs[0]["title"], "Standup (moved)")


class UnwalkableRuleTests(TestCase):
    """Iteration is where a broken rruleset actually fails.

    ``rrulestr`` builds a set out of parts it never checks are comparable, so
    the TypeError lands on whichever pair the merge reaches first - which can
    be well past the first occurrence ``parse`` pulls. Both expansion entry
    points truncate the series rather than the request.
    """

    class _Exploding:
        """An rruleset stand-in that yields once, then cannot compare."""

        def __init__(self, first):
            self.first = first

        def __iter__(self):
            yield self.first
            raise TypeError("can't compare offset-naive and offset-aware datetimes")

    def setUp(self):
        self.user = User.objects.create_user(username="boom", password="pass")
        self.cal = Calendar.objects.create(name="Test", owner=self.user)
        self.now = timezone.now().replace(hour=10, minute=0, second=0, microsecond=0)
        self.master = Event(
            calendar=self.cal,
            owner=self.user,
            title="Recurring",
            start=self.now,
        )
        apply_rule(self.master, "RRULE:FREQ=DAILY")
        self.master.save()

    def test_occurrences_in_range_truncates_instead_of_raising(self):
        with patch(
            "workspace.calendar.recurrence.parse",
            return_value=self._Exploding(self.now),
        ):
            with self.assertLogs("workspace.calendar.recurrence", "WARNING") as logs:
                occs = list(
                    occurrences_in_range(
                        self.master, self.now, self.now + timedelta(days=5)
                    )
                )
        self.assertEqual(occs, [self.now])
        self.assertIn("unwalkable", logs.output[0])

    def test_next_occurrences_after_truncates_instead_of_raising(self):
        with patch(
            "workspace.calendar.recurrence.parse",
            return_value=self._Exploding(self.now),
        ):
            with self.assertLogs("workspace.calendar.recurrence", "WARNING"):
                occs = list(next_occurrences_after(self.master, self.now, limit=5))
        self.assertEqual(occs, [self.now])

    def test_floating_rdate_master_expands_instead_of_raising(self):
        # An unbounded RRULE plus a naive RDATE: the write succeeds because
        # the unbounded rule short-circuits the bound search, so the row
        # reaches every window query in the app.
        master = Event(
            calendar=self.cal,
            owner=self.user,
            title="Floating",
            start=datetime(2026, 1, 6, 10, tzinfo=UTC),
        )
        apply_rule(master, "RRULE:FREQ=WEEKLY\nRDATE:20260501T090000")
        master.save()
        self.assertTrue(master.is_recurring)
        occs = list(
            occurrences_in_range(
                master,
                datetime(2026, 4, 28, tzinfo=UTC),
                datetime(2026, 5, 5, tzinfo=UTC),
            )
        )
        self.assertIn(datetime(2026, 5, 1, 9, tzinfo=UTC), occs)


class NextOccurrencesBudgetTests(TestCase):
    """``next_occurrences_after`` needs a pre-window budget of its own.

    Delegating the skip to ``rule.xafter`` hides an unbounded walk inside
    dateutil: a budget that counts yielded items never fires, because a dense
    old series yields nothing for as long as it takes to reach the window.
    The agenda calls this once per series with no limit, so one
    such row wedges an agenda request indefinitely.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="dense", password="pass")
        self.cal = Calendar.objects.create(name="Test", owner=self.user)

    def test_dense_old_zoned_master_stops_at_the_budget(self):
        master = Event(
            calendar=self.cal,
            owner=self.user,
            title="Every second",
            start=datetime(2024, 1, 1, 9, tzinfo=UTC),
            timezone="Europe/Paris",
        )
        apply_rule(master, "RRULE:FREQ=SECONDLY")
        master.save()

        with self.assertLogs("workspace.calendar.recurrence", "WARNING") as logs:
            occs = list(
                next_occurrences_after(
                    master, datetime(2026, 1, 1, tzinfo=UTC), limit=5
                )
            )
        # Structural: the walk stops at the pre-window budget rather than
        # grinding through two years of seconds. Asserted by the log and the
        # empty result, not by a wall clock the CI runner does not control.
        self.assertEqual(occs, [])
        self.assertIn("skipping to the window", logs.output[0])
