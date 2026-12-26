from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.models_external import ExternalCalendar
from workspace.calendar.recurrence import occurrences_in_range
from workspace.calendar.services.event_scope import (
    EventScopeError,
    cancel_event,
    update_event,
)
from workspace.calendar.services.recurrence_rule import apply_rule, to_simple

User = get_user_model()

PARIS = "Europe/Paris"


class UpdateWritesOnlyWhatItChangesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def test_an_edit_keeps_what_another_writer_changed_since_the_load(self):
        """An ICS update lands between the request's read and its write."""
        event = Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="Review",
            location="Room 1",
            start=datetime(2026, 3, 16, 9, 0, tzinfo=UTC),
            end=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        )
        Event.objects.filter(pk=event.pk).update(location="Room 2", ical_sequence=3)

        update_event(event, {"title": "Design review"}, self.user, scope="all")

        event.refresh_from_db()
        self.assertEqual(event.title, "Design review")
        self.assertEqual(event.location, "Room 2")
        self.assertEqual(event.ical_sequence, 3)


class ScopedEditStorageInvariantsTests(TestCase):
    """The derived rows a scoped edit writes must respect the storage contract."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def _weekly(self, **kwargs):
        defaults = {
            "calendar": self.calendar,
            "owner": self.user,
            "title": "Weekly",
            # A March start: the third occurrence lands after the European DST
            # switch on the last Sunday of the month.
            "start": datetime(2026, 3, 16, 9, 0, tzinfo=UTC),
            "end": datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        }
        event = Event(**{**defaults, **kwargs})
        apply_rule(event, "RRULE:FREQ=WEEKLY;INTERVAL=1")
        event.save()
        return event

    def test_future_split_carries_the_series_timezone(self):
        master = self._weekly(timezone=PARIS)
        third = master.start + timedelta(weeks=2)

        new_master = update_event(
            master,
            {"title": "Renamed"},
            self.user,
            scope="future",
            original_start=third,
        )

        # A blank timezone selects the legacy fixed-step UTC expansion, which
        # walks the local wall clock by an hour across the DST boundary.
        self.assertEqual(new_master.timezone, PARIS)

    def test_future_split_of_an_all_day_series_stays_zone_less(self):
        master = self._weekly(
            all_day=True,
            start=datetime(2026, 3, 16, tzinfo=UTC),
            end=None,
            timezone="",
        )
        third = master.start + timedelta(weeks=2)

        new_master = update_event(
            master,
            {"title": "Renamed"},
            self.user,
            scope="future",
            original_start=third,
        )

        self.assertEqual(new_master.timezone, "")

    def test_exception_on_an_all_day_series_is_normalized_to_midnight(self):
        master = self._weekly(
            all_day=True,
            start=datetime(2026, 3, 16, tzinfo=UTC),
            end=None,
            timezone="",
        )
        second = master.start + timedelta(weeks=1)

        # all_day is inherited from the master, so a payload that only moves
        # the start never goes through the serializer's normalization.
        exc = update_event(
            master,
            {"start": datetime(2026, 3, 24, 14, 30, tzinfo=UTC)},
            self.user,
            scope="this",
            original_start=second,
        )

        self.assertTrue(exc.all_day)
        self.assertEqual(exc.start, datetime(2026, 3, 24, tzinfo=UTC))

    def test_future_split_of_an_all_day_series_normalizes_a_moved_start(self):
        master = self._weekly(
            all_day=True,
            start=datetime(2026, 3, 16, tzinfo=UTC),
            end=None,
            timezone="",
        )
        third = master.start + timedelta(weeks=2)

        new_master = update_event(
            master,
            {"start": datetime(2026, 3, 31, 8, 15, tzinfo=UTC)},
            self.user,
            scope="future",
            original_start=third,
        )

        self.assertEqual(new_master.start, datetime(2026, 3, 31, tzinfo=UTC))

    def test_cancelling_one_occurrence_leaves_the_series_alone(self):
        master = self._weekly()
        second = master.start + timedelta(weeks=1)

        cancel_event(master, self.user, scope="this", original_start=second)

        master.refresh_from_db()
        self.assertIsNone(master.recurrence_until)
        self.assertEqual(
            Event.objects.filter(recurrence_parent=master, is_cancelled=True).count(), 1
        )


class MoveToExternalCalendarTests(TestCase):
    """An event never moves into a calendar fed by an ICS subscription."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.feed = Calendar.objects.create(name="Holidays", owner=self.user)
        ExternalCalendar.objects.create(
            calendar=self.feed, url="https://feed.test/holidays.ics"
        )

    def _event(self, rule=""):
        event = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Standup",
            start=datetime(2026, 3, 16, 9, 0, tzinfo=UTC),
            end=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
        )
        apply_rule(event, rule)
        event.save()
        return event

    def test_moving_an_event_into_an_external_calendar_is_refused(self):
        event = self._event()

        with self.assertRaises(EventScopeError) as ctx:
            update_event(event, {"calendar_id": self.feed.pk}, self.user, scope="all")

        self.assertEqual(ctx.exception.status_code, 403)
        event.refresh_from_db()
        self.assertEqual(event.calendar_id, self.calendar.pk)

    def test_future_split_into_an_external_calendar_stays_in_the_series_calendar(
        self,
    ):
        master = self._event("RRULE:FREQ=WEEKLY")

        new_master = update_event(
            master,
            {"calendar_id": self.feed.pk},
            self.user,
            scope="future",
            original_start=master.start + timedelta(weeks=2),
        )

        new_master.refresh_from_db()
        self.assertEqual(new_master.calendar_id, self.calendar.pk)


class TruncatedSeriesBoundTests(TestCase):
    """The cut arrives as the caller's clock shows it, the rule is read in the
    series' zone."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def _daily(self, start, **kwargs):
        event = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Daily",
            start=start,
            end=start + timedelta(hours=1),
            **kwargs,
        )
        apply_rule(event, "RRULE:FREQ=DAILY")
        event.save()
        return event

    def _days_left(self, event):
        event.refresh_from_db()
        return [
            occurrence.day
            for occurrence in occurrences_in_range(
                event,
                datetime(2027, 1, 1, tzinfo=UTC),
                datetime(2027, 1, 20, tzinfo=UTC),
            )
        ]

    def test_all_day_series_stops_the_day_before_the_cut(self):
        for zone in ("Europe/Paris", "America/Los_Angeles"):
            with self.subTest(zone=zone):
                event = self._daily(datetime(2027, 1, 1, tzinfo=UTC), all_day=True)
                seventh = datetime(2027, 1, 7, tzinfo=UTC).astimezone(ZoneInfo(zone))

                cancel_event(event, self.user, scope="future", original_start=seventh)

                self.assertEqual(self._days_left(event), [1, 2, 3, 4, 5, 6])
                # What the repeat picker shows, and writes back when saved.
                self.assertEqual(
                    to_simple(event.recurrence_rule)["until"], date(2027, 1, 6)
                )

    def test_timed_series_cut_from_another_zone(self):
        for zone in ("Asia/Tokyo", "America/Los_Angeles"):
            with self.subTest(zone=zone):
                event = self._daily(datetime(2027, 1, 1, 9, tzinfo=UTC), timezone=PARIS)
                seventh = datetime(2027, 1, 7, 9, tzinfo=UTC).astimezone(ZoneInfo(zone))

                cancel_event(event, self.user, scope="future", original_start=seventh)

                self.assertEqual(self._days_left(event), [1, 2, 3, 4, 5, 6])
                # The picker shows the reader's day of the bound, and writes
                # the end of that day back: it must be the last day kept.
                until = to_simple(event.recurrence_rule)["until"]
                self.assertEqual(
                    until.astimezone(ZoneInfo(zone)).date(), date(2027, 1, 6)
                )

    def test_the_last_date_kept_may_be_an_added_one(self):
        event = self._daily(datetime(2027, 1, 1, 9, tzinfo=UTC))
        apply_rule(event, "RRULE:FREQ=WEEKLY\nRDATE:20270104T090000Z")
        event.save()

        cancel_event(
            event,
            self.user,
            scope="future",
            original_start=datetime(2027, 1, 8, 9, tzinfo=UTC),
        )

        self.assertEqual(self._days_left(event), [1, 4])
