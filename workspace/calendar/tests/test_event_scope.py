from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils.timezone import override as override_timezone

from workspace.calendar.models import Calendar, Event
from workspace.calendar.models_external import ExternalCalendar
from workspace.calendar.recurrence import occurrences_in_range
from workspace.calendar.services.event_listing import EventListing
from workspace.calendar.services.event_scope import (
    EventScopeError,
    cancel_event,
    update_event,
)
from workspace.calendar.services.ical_objects import render_object
from workspace.calendar.services.recurrence_rule import apply_rule, to_simple
from workspace.calendar.services.sync_log import changes_since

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


class SeriesEditedFromAnOccurrenceTests(TestCase):
    """The dates of an edit are those of the occurrence it was made from."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)

    def _series(self, start, rule="RRULE:FREQ=WEEKLY;COUNT=5", **kwargs):
        fields = {"end": start + timedelta(hours=1), **kwargs}
        event = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Weekly",
            start=start,
            **fields,
        )
        apply_rule(event, rule)
        event.save()
        return event

    def _edit(self, event, data, slot):
        update_event(event, data, self.user, scope="all", original_start=slot)
        event.refresh_from_db()

    def _starts(self, event):
        return list(
            occurrences_in_range(
                event,
                datetime(2026, 1, 1, tzinfo=UTC),
                datetime(2028, 1, 1, tzinfo=UTC),
            )
        )

    def test_a_new_title_with_the_dates_on_screen_keeps_every_occurrence(self):
        start = datetime(2026, 7, 1, 9, tzinfo=UTC)
        event = self._series(start)
        before = self._starts(event)
        third = start + timedelta(weeks=2)

        self._edit(
            event,
            {"title": "Renamed", "start": third, "end": third + timedelta(hours=1)},
            third,
        )

        self.assertEqual(event.title, "Renamed")
        self.assertEqual(len(before), 5)
        self.assertEqual(self._starts(event), before)
        self.assertEqual(event.end, start + timedelta(hours=1))

    def test_a_later_start_moves_every_occurrence_as_much(self):
        start = datetime(2026, 7, 1, 9, tzinfo=UTC)
        event = self._series(start)
        third = start + timedelta(weeks=2)
        hour = timedelta(hours=1)
        expected = [occurrence + hour for occurrence in self._starts(event)]

        # Without an end, the occurrences last as long as before.
        for data in (
            {"start": third + hour, "end": third + 2 * hour},
            {"start": third + 2 * hour},
        ):
            with self.subTest(data=data):
                self._edit(event, data, third)
                self.assertEqual(self._starts(event), expected)
                self.assertEqual(event.end - event.start, hour)
            third += hour
            expected = [occurrence + hour for occurrence in expected]

    def test_a_new_end_changes_how_long_every_occurrence_lasts(self):
        start = datetime(2026, 7, 1, 9, tzinfo=UTC)
        event = self._series(start)
        third = start + timedelta(weeks=2)

        self._edit(event, {"end": third + timedelta(hours=3)}, third)
        self.assertEqual((event.start, event.end), (start, start + timedelta(hours=3)))

        self._edit(event, {"start": third, "end": None}, third)
        self.assertEqual((event.start, event.end), (start, None))

    def test_the_move_is_measured_on_the_clock_of_the_series(self):
        """Edited in summer, a series begun in winter moves by the wall clock."""
        paris = ZoneInfo(PARIS)
        event = self._series(
            datetime(2026, 1, 7, 0, 30, tzinfo=paris).astimezone(UTC),
            "RRULE:FREQ=WEEKLY",
            timezone=PARIS,
        )
        slot = datetime(2026, 7, 15, 0, 30, tzinfo=paris)

        self._edit(event, {"start": slot.replace(day=16, hour=23)}, slot)

        self.assertEqual(event.start, datetime(2026, 1, 8, 23, 30, tzinfo=paris))
        self.assertIn(datetime(2026, 7, 16, 23, 30, tzinfo=paris), self._starts(event))

    def test_an_all_day_series_moves_by_whole_days_in_every_zone(self):
        for zone in ("Asia/Tokyo", "America/Los_Angeles"):
            with self.subTest(zone=zone), override_timezone(zone):
                event = self._series(
                    datetime(2026, 7, 1, tzinfo=UTC),
                    end=datetime(2026, 7, 2, tzinfo=UTC),
                    all_day=True,
                )
                slot = datetime(2026, 7, 15, tzinfo=UTC).astimezone(ZoneInfo(zone))

                self._edit(event, {"start": datetime(2026, 7, 15, tzinfo=UTC)}, slot)
                self.assertEqual(event.start, datetime(2026, 7, 1, tzinfo=UTC))

                self._edit(event, {"start": datetime(2026, 7, 16, tzinfo=UTC)}, slot)
                self.assertEqual(
                    (event.start, event.end),
                    (
                        datetime(2026, 7, 2, tzinfo=UTC),
                        datetime(2026, 7, 3, tzinfo=UTC),
                    ),
                )

    def test_a_series_turned_all_day_keeps_its_first_day(self):
        with override_timezone("Asia/Tokyo"):
            # 08:00 on 1 July in Tokyo, still 30 June in UTC.
            event = self._series(
                datetime(2026, 6, 30, 23, tzinfo=UTC), timezone="Asia/Tokyo"
            )

            self._edit(
                event,
                {
                    "all_day": True,
                    "start": datetime(2026, 7, 15, tzinfo=UTC),
                    "end": datetime(2026, 7, 16, tzinfo=UTC),
                },
                datetime(2026, 7, 14, 23, tzinfo=UTC),
            )

        self.assertEqual(
            (event.start, event.end),
            (datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC)),
        )

    def test_an_all_day_series_given_a_time_keeps_its_first_day(self):
        event = self._series(
            datetime(2026, 7, 1, tzinfo=UTC),
            end=datetime(2026, 7, 2, tzinfo=UTC),
            all_day=True,
        )

        self._edit(
            event,
            {
                "all_day": False,
                "start": datetime(2026, 7, 15, 9, tzinfo=UTC),
                "end": datetime(2026, 7, 15, 10, tzinfo=UTC),
            },
            datetime(2026, 7, 15, tzinfo=UTC),
        )

        self.assertEqual(
            (event.start, event.end),
            (datetime(2026, 7, 1, 9, tzinfo=UTC), datetime(2026, 7, 1, 10, tzinfo=UTC)),
        )

    def test_an_occurrence_changed_on_its_own_does_not_lend_its_dates(self):
        start = datetime(2026, 7, 1, 9, tzinfo=UTC)
        event = self._series(start)
        slot = start + timedelta(weeks=2)
        own_start = slot + timedelta(days=1)
        own_end = own_start + timedelta(hours=3)
        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="Moved",
            start=own_start,
            end=own_end,
            recurrence_parent=event,
            original_start=slot,
        )

        self._edit(event, {"start": own_start, "end": own_end}, slot)
        self.assertEqual((event.start, event.end), (start, start + timedelta(hours=1)))

        hour = timedelta(hours=1)
        self._edit(event, {"start": own_start + hour, "end": own_end + hour}, slot)
        self.assertEqual((event.start, event.end), (start + hour, start + 2 * hour))

    def test_without_an_occurrence_the_dates_are_those_of_the_series(self):
        event = self._series(datetime(2026, 7, 1, 9, tzinfo=UTC))
        moved = datetime(2026, 7, 8, 9, tzinfo=UTC)

        update_event(event, {"start": moved}, self.user, scope="all")

        event.refresh_from_db()
        self.assertEqual(event.start, moved)


class SeriesTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.other = Calendar.objects.create(name="Private", owner=self.user)

    def _series(self, start, rule="RRULE:FREQ=WEEKLY", **fields):
        event = Event(
            **{
                "calendar": self.calendar,
                "owner": self.user,
                "title": "Standup",
                "start": start,
                "end": start + timedelta(hours=1),
                **fields,
            }
        )
        apply_rule(event, rule)
        event.save()
        return event

    def _cancel(self, series, slot, scope="this"):
        cancel_event(series, self.user, scope=scope, original_start=slot)

    def _edit(self, series, data, slot, scope="this"):
        return update_event(series, data, self.user, scope=scope, original_start=slot)

    def _shown(self, days=60, tz=UTC):
        """(title, local start) of what the calendar shows from January on."""
        rows = EventListing(
            self.user,
            start=datetime(2026, 1, 1, tzinfo=tz),
            end=datetime(2026, 1, 1, tzinfo=tz) + timedelta(days=days),
        )
        return [
            (
                row.data["title"],
                row.data["start"]
                if row.data["is_all_day"]
                else f"{row.position[0].astimezone(tz):%m-%d %H:%M}",
            )
            for row in rows[:]
        ]

    def _starts(self, **kwargs):
        return [start for _title, start in self._shown(**kwargs)]


class SeriesMovedToAnotherCalendarTests(SeriesTestCase):
    def test_its_changed_and_cancelled_occurrences_go_with_it(self):
        first = datetime(2026, 1, 5, 9, tzinfo=UTC)
        series = self._series(first)
        self._edit(series, {"title": "Demo"}, first + timedelta(weeks=1))
        self._cancel(series, first + timedelta(weeks=2))
        shown = self._shown(days=30)

        update_event(series, {"calendar_id": self.other.pk}, self.user, scope="all")

        self.assertEqual(
            set(series.exceptions.values_list("calendar", flat=True)), {self.other.pk}
        )
        self.calendar.delete()
        self.assertEqual(self._shown(days=30), shown)

    def test_one_filed_elsewhere_stays_there_until_the_series_moves(self):
        first = datetime(2026, 1, 5, 9, tzinfo=UTC)
        series = self._series(first)
        private = self._edit(series, {"title": "Doctor"}, first)
        Event.objects.filter(pk=private.pk).update(calendar=self.other)
        third = Calendar.objects.create(name="Team", owner=self.user)

        # The page sends the calendar whether or not it was changed.
        for calendar, expected in (
            (self.calendar, self.other),
            (third, third),
        ):
            with self.subTest(calendar=calendar.name):
                update_event(
                    series,
                    {"title": "Sync", "calendar_id": calendar.pk},
                    self.user,
                    scope="all",
                )
                private.refresh_from_db()
                self.assertEqual(private.calendar, expected)

    def test_one_occurrence_is_refused_another_calendar_every_time(self):
        first = datetime(2026, 1, 5, 9, tzinfo=UTC)
        series = self._series(first)
        elsewhere = {"title": "Demo", "calendar_id": self.other.pk}

        with self.assertRaises(EventScopeError):
            self._edit(series, elsewhere, first)
        self.assertFalse(series.exceptions.exists())

        # The page sends the calendar whether or not it was changed.
        changed = self._edit(
            series, {"title": "Demo", "calendar_id": self.calendar.pk}, first
        )
        with self.assertRaises(EventScopeError):
            self._edit(series, elsewhere, first)
        changed.refresh_from_db()
        self.assertEqual(changed.calendar_id, self.calendar.pk)


class SeriesMovedInTimeTests(SeriesTestCase):
    """What was changed or cancelled on its own stays so at the new time."""

    def setUp(self):
        super().setUp()
        self.first = datetime(2026, 1, 5, 9, tzinfo=UTC)

    def test_cancelled_and_moved_occurrences_keep_their_slots(self):
        series = self._series(self.first)
        second, third, fourth = (
            self.first + timedelta(weeks=weeks) for weeks in (1, 2, 3)
        )
        self._cancel(series, second)
        self._edit(series, {"start": third + timedelta(days=1, hours=5)}, third)
        self._edit(series, {"title": "Demo"}, fourth)

        self._edit(
            series,
            {"start": self.first + timedelta(hours=1)},
            self.first,
            scope="all",
        )

        self.assertEqual(
            self._shown(days=30),
            [
                ("Standup", "01-05 10:00"),
                ("Standup", "01-20 14:00"),
                ("Demo", "01-26 10:00"),
            ],
        )

    def test_slots_move_on_the_clock_of_the_series(self):
        paris = ZoneInfo(PARIS)
        first = datetime(2026, 3, 16, 9, tzinfo=paris)
        series = self._series(first.astimezone(UTC), timezone=PARIS)
        # On the other side of the clock change of 29 March.
        self._cancel(series, datetime(2026, 4, 6, 9, tzinfo=paris))

        self._edit(series, {"start": first.replace(day=17)}, first, scope="all")

        self.assertEqual(
            self._starts(days=110, tz=paris),
            ["03-17 09:00", "03-24 09:00", "03-31 09:00", "04-14 09:00"],
        )

    def test_a_rule_that_names_its_days_keeps_them(self):
        series = self._series(self.first, "RRULE:FREQ=WEEKLY;BYDAY=MO,TU")
        self._cancel(series, datetime(2026, 1, 12, 9, tzinfo=UTC))

        self._edit(
            series,
            {"start": datetime(2026, 1, 6, 10, tzinfo=UTC)},
            self.first,
            scope="all",
        )

        self.assertEqual(self._starts(days=14), ["01-06 10:00", "01-13 10:00"])

    def test_dates_a_client_excluded_or_added_move_too(self):
        series = self._series(
            self.first,
            "RRULE:FREQ=WEEKLY;UNTIL=20260126T090000Z\n"
            "EXDATE:20260112T090000Z\nRDATE:20260115T090000Z",
        )

        self._edit(
            series,
            {"start": self.first + timedelta(hours=2)},
            self.first,
            scope="all",
        )

        self.assertEqual(
            self._starts(), ["01-05 11:00", "01-15 11:00", "01-19 11:00", "01-26 11:00"]
        )

    def test_the_hours_a_rule_names_do_not_move(self):
        series = self._series(self.first, "RRULE:FREQ=DAILY;BYHOUR=9,15;COUNT=6")
        afternoon = self.first.replace(hour=15)
        self._cancel(series, afternoon)
        self._edit(series, {"title": "Demo"}, afternoon + timedelta(days=1))

        self._edit(
            series,
            {"start": self.first + timedelta(hours=1, minutes=30)},
            self.first,
            scope="all",
        )

        # The hours are the rule's, the minutes those of the start.
        self.assertEqual(
            self._shown(),
            [
                ("Standup", "01-06 09:30"),
                ("Demo", "01-06 15:30"),
                ("Standup", "01-07 09:30"),
                ("Standup", "01-07 15:30"),
                ("Standup", "01-08 09:30"),
            ],
        )

    def test_days_named_by_both_rules_stay_when_the_rest_changes(self):
        series = self._series(self.first, "RRULE:FREQ=WEEKLY;BYDAY=MO,TU")
        self._cancel(series, datetime(2026, 1, 12, 9, tzinfo=UTC))

        self._edit(
            series,
            {
                "start": datetime(2026, 1, 6, 9, tzinfo=UTC),
                "recurrence_rule": "RRULE:FREQ=WEEKLY;BYDAY=MO,TU;COUNT=3",
            },
            self.first,
            scope="all",
        )

        self.assertEqual(self._starts(), ["01-06 09:00", "01-13 09:00"])

    def test_two_rules_each_move_their_own_occurrences(self):
        series = self._series(
            self.first,
            "RRULE:FREQ=DAILY;BYHOUR=15;COUNT=9\nRRULE:FREQ=WEEKLY;COUNT=3",
        )
        self._cancel(series, self.first + timedelta(weeks=1))
        self._cancel(series, self.first + timedelta(hours=6))

        self._edit(
            series, {"start": self.first.replace(hour=10)}, self.first, scope="all"
        )

        starts = self._starts()
        self.assertEqual(
            [start for start in starts if not start.endswith("15:00")],
            ["01-05 10:00", "01-19 10:00"],
        )
        self.assertNotIn("01-05 15:00", starts)

    def test_a_slot_the_walk_reaches_out_of_order_is_kept(self):
        paris = ZoneInfo(PARIS)
        first = datetime(2026, 3, 29, tzinfo=paris)
        # 02:30 does not exist that day: read an hour late, it comes out
        # before 03:00, which is earlier.
        series = self._series(
            first.astimezone(UTC),
            "RRULE:FREQ=WEEKLY;COUNT=4;BYDAY=SU;BYHOUR=2,3;BYMINUTE=0,30;BYSETPOS=2,3",
            timezone=PARIS,
        )
        slot = datetime(2026, 3, 29, 1, tzinfo=UTC)
        self._cancel(series, slot)

        update_event(series, {"start": first.replace(hour=1)}, self.user, scope="all")

        self.assertEqual(series.exceptions.get().original_start, slot)

    def test_a_series_turned_all_day_keeps_its_changes_on_their_own_days(self):
        paris = ZoneInfo(PARIS)
        first = datetime(2026, 3, 28, 1, 30, tzinfo=paris)
        series = self._series(
            first.astimezone(UTC), "RRULE:FREQ=DAILY;COUNT=4", timezone=PARIS
        )
        # Read in UTC, the zone of the edit, both are on 29 March.
        for day, title in ((29, "Demo"), (30, "Retro")):
            self._edit(series, {"title": title}, first.replace(day=day))

        with override_timezone("UTC"):
            update_event(
                series,
                {
                    "all_day": True,
                    "start": datetime(2026, 3, 28, tzinfo=UTC),
                    "end": datetime(2026, 3, 29, tzinfo=UTC),
                },
                self.user,
                scope="all",
            )

        self.assertEqual(
            self._shown(days=120),
            [
                ("Standup", "2026-03-28"),
                ("Demo", "2026-03-29"),
                ("Retro", "2026-03-30"),
                ("Standup", "2026-03-31"),
            ],
        )

    def test_a_move_that_brings_two_changes_to_one_instant_is_refused(self):
        paris = ZoneInfo(PARIS)
        first = datetime(2026, 3, 28, 2, tzinfo=paris)
        series = self._series(
            first.astimezone(UTC), "RRULE:FREQ=WEEKLY;BYHOUR=2,3", timezone=PARIS
        )
        self._edit(series, {"title": "Demo"}, first)
        self._edit(series, {"title": "Retro"}, first.replace(hour=3))
        shown = self._shown(days=100)

        # On 29 March 02:00 does not exist, and is 03:00.
        with self.assertRaises(EventScopeError):
            update_event(
                Event.objects.get(pk=series.pk),
                {"start": first.replace(day=29)},
                self.user,
                scope="all",
            )

        self.assertEqual(self._shown(days=100), shown)

    def test_a_slot_too_far_to_check_is_kept(self):
        hours = ",".join(map(str, range(24)))
        first = datetime(2026, 1, 1, tzinfo=UTC)
        series = self._series(first, f"RRULE:FREQ=DAILY;BYHOUR={hours}")
        self._cancel(series, first + timedelta(days=1))
        self._cancel(series, first + timedelta(days=1200))

        self._edit(series, {"start": first + timedelta(days=1)}, first, scope="all")

        self.assertEqual(
            set(series.exceptions.values_list("original_start", flat=True)),
            {first + timedelta(days=2), first + timedelta(days=1201)},
        )

    def test_a_slot_the_new_rule_does_not_have_is_dropped(self):
        series = self._series(self.first, "RRULE:FREQ=DAILY")
        self._edit(series, {"title": "Demo"}, self.first + timedelta(days=1))
        self._edit(series, {"title": "Retro"}, self.first + timedelta(days=7))

        self._edit(
            series,
            {
                "start": self.first + timedelta(hours=1),
                "recurrence_rule": "RRULE:FREQ=WEEKLY",
            },
            self.first,
            scope="all",
        )

        self.assertEqual(
            self._shown(days=14), [("Standup", "01-05 10:00"), ("Retro", "01-12 10:00")]
        )

    def test_a_series_turned_all_day_keeps_what_was_cancelled(self):
        with override_timezone("Asia/Tokyo"):
            # 08:00 in Tokyo, the day before in UTC.
            first = datetime(2026, 1, 4, 23, tzinfo=UTC)
            series = self._series(first, timezone="Asia/Tokyo")
            self._cancel(series, first + timedelta(weeks=1))

            self._edit(
                series,
                {
                    "all_day": True,
                    "start": datetime(2026, 1, 5, tzinfo=UTC),
                    "end": datetime(2026, 1, 6, tzinfo=UTC),
                },
                first,
                scope="all",
            )

        self.assertEqual(
            self._starts(days=30), ["2026-01-05", "2026-01-19", "2026-01-26"]
        )

    def test_the_synced_object_is_reported_changed_once_moved(self):
        series = self._series(self.first)
        self._cancel(series, self.first + timedelta(weeks=1))
        self.calendar.refresh_from_db()
        revision = self.calendar.sync_revision

        self._edit(
            series, {"start": self.first + timedelta(hours=1)}, self.first, scope="all"
        )

        self.assertEqual(
            [change.event_uuid for change in changes_since(self.calendar.pk, revision)],
            [series.pk],
        )
        self.assertIn(
            "EXDATE:20260112T100000Z",
            render_object(series, series.exceptions.all()),
        )


class AllDaySeriesGivenATimeTests(SeriesTestCase):
    def test_it_keeps_its_time_across_a_clock_change(self):
        paris = ZoneInfo(PARIS)
        for scope in ("all", "future"):
            for day in (9, 30):
                with self.subTest(scope=scope, day=day), override_timezone(PARIS):
                    Event.objects.all().delete()
                    series = self._series(
                        datetime(2026, 3, 9, tzinfo=UTC),
                        end=datetime(2026, 3, 10, tzinfo=UTC),
                        all_day=True,
                    )
                    self._cancel(series, datetime(2026, 4, 6, tzinfo=UTC))
                    typed = datetime(2026, 3, day, 9, tzinfo=paris)

                    written = self._edit(
                        series,
                        {
                            "all_day": False,
                            "start": typed,
                            "end": typed + timedelta(hours=1),
                        },
                        datetime(2026, 3, day, tzinfo=UTC),
                        scope=scope,
                    )

                    self.assertEqual(written.timezone, PARIS)
                    self.assertEqual(written.end - written.start, timedelta(hours=1))
                    shown = self._starts(days=105, tz=paris)
                    self.assertIn("03-30 09:00", shown)
                    self.assertIn("04-13 09:00", shown)
                    if scope == "all" or day == 9:
                        self.assertEqual(
                            shown,
                            [
                                f"{when} 09:00"
                                for when in (
                                    "03-09",
                                    "03-16",
                                    "03-23",
                                    "03-30",
                                    "04-13",
                                )
                            ],
                        )


class SplitAtTheFirstOccurrenceTests(SeriesTestCase):
    """A split that leaves the old half nothing to show leaves no old half."""

    def setUp(self):
        super().setUp()
        self.first = datetime(2026, 1, 5, 9, tzinfo=UTC)
        self.series = self._series(self.first)
        self.second = self.first + timedelta(weeks=1)

    def test_deleting_from_the_first_occurrence_deletes_the_series(self):
        self._cancel(self.series, self.first, scope="future")

        self.assertFalse(Event.objects.exists())

    def test_editing_from_the_first_occurrence_edits_the_series(self):
        self._cancel(self.series, self.second)

        written = self._edit(
            self.series,
            {"title": "Retro", "start": self.first + timedelta(hours=1)},
            self.first,
            scope="future",
        )

        self.assertEqual(written.pk, self.series.pk)
        self.assertEqual(
            self._shown(days=20), [("Retro", "01-05 10:00"), ("Retro", "01-19 10:00")]
        )

    def test_a_series_whose_earlier_occurrences_were_cancelled_goes_too(self):
        self._cancel(self.series, self.first)

        written = self._edit(
            self.series,
            {"title": "Daily", "recurrence_rule": "RRULE:FREQ=DAILY;COUNT=2"},
            self.second,
            scope="future",
        )

        self.assertEqual(list(Event.objects.all()), [written])
        self.assertEqual(self._starts(), ["01-12 09:00", "01-13 09:00"])

        self._cancel(written, self.second)
        self._cancel(written, self.second + timedelta(days=1), scope="future")
        self.assertFalse(Event.objects.exists())

    def test_an_earlier_occurrence_moved_on_its_own_keeps_the_series(self):
        self._edit(self.series, {"start": self.first + timedelta(days=1)}, self.first)

        self._cancel(self.series, self.second, scope="future")

        self.assertEqual(self._starts(), ["01-06 09:00"])


class SplitOfASeriesChangedSinceTests(SeriesTestCase):
    """A calendar client moved the series between the read and the split."""

    def setUp(self):
        super().setUp()
        self.first = datetime(2026, 1, 5, 9, tzinfo=UTC)
        self.cut = self.first + timedelta(weeks=1)
        stored = self._series(self.cut)
        self.stale = Event.objects.get(pk=stored.pk)
        Event.objects.filter(pk=stored.pk).update(
            start=self.first, end=self.first + timedelta(hours=1)
        )

    def test_deleting_the_following_ones_keeps_the_earlier_one(self):
        self._cancel(self.stale, self.cut, scope="future")
        self.assertEqual(self._starts(), ["01-05 09:00"])

    def test_editing_the_following_ones_keeps_the_earlier_one(self):
        self._edit(self.stale, {"title": "Demo"}, self.cut, scope="future")
        self.assertEqual(
            self._shown(days=20),
            [
                ("Standup", "01-05 09:00"),
                ("Demo", "01-12 09:00"),
                ("Demo", "01-19 09:00"),
            ],
        )

    def test_a_series_deleted_since_is_not_found(self):
        Event.objects.filter(pk=self.stale.pk).delete()
        with self.assertRaises(EventScopeError) as refused:
            self._cancel(self.stale, self.cut, scope="future")
        self.assertEqual(refused.exception.status_code, 404)


class SplitHalvesTests(SeriesTestCase):
    """The two halves of a split hold the occurrences the series had."""

    def setUp(self):
        super().setUp()
        self.first = datetime(2026, 1, 1, 9, tzinfo=UTC)

    def _split(self, rule, slot, data=None, **fields):
        """What is shown before the split, and by each half after it."""
        series = self._series(self.first, rule, **fields)
        before = self._starts()
        self._edit(series, data or {"title": "New"}, slot, scope="future")
        shown = self._shown()
        self.assertEqual([start for _title, start in shown], before)
        halves = {"Standup": [], "New": []}
        for title, start in shown:
            halves[title].append(start)
        return halves["Standup"], halves["New"]

    def test_a_count_leaves_out_excluded_and_extra_dates(self):
        old, new = self._split(
            "RRULE:FREQ=DAILY;COUNT=10\nEXDATE:20260107T090000Z\nRDATE:20260120T090000Z",
            self.first + timedelta(days=3),
        )
        self.assertEqual((len(old), len(new)), (3, 7))

    def test_a_rule_without_its_property_name(self):
        slot = self.first + timedelta(days=3)
        old, new = self._split("FREQ=DAILY;COUNT=10", slot)
        self.assertEqual((len(old), len(new)), (3, 7))

        Event.objects.all().delete()
        series = self._series(self.first, "FREQ=DAILY;COUNT=10")
        self._cancel(series, slot, scope="future")
        self.assertEqual(len(self._shown()), 3)

    def test_the_rule_sent_back_as_it_was_read_is_not_counted_again(self):
        rule = "RRULE:FREQ=DAILY;COUNT=10"
        old, new = self._split(
            rule,
            self.first + timedelta(days=3),
            {"title": "New", "recurrence_rule": rule},
        )
        self.assertEqual((len(old), len(new)), (3, 7))

    def test_an_earlier_extra_date_stays_in_the_old_half(self):
        rule = "RRULE:FREQ=WEEKLY\nRDATE:20260103T090000Z"
        # Another rule, sent with the dates of the one it was read from.
        other = "RRULE:FREQ=WEEKLY;UNTIL=20270101T000000Z\nRDATE:20260103T090000Z"
        for sent in ({}, {"recurrence_rule": rule}, {"recurrence_rule": other}):
            with self.subTest(sent=sent):
                Event.objects.all().delete()
                old, _new = self._split(
                    rule, self.first + timedelta(weeks=2), {"title": "New", **sent}
                )
                self.assertEqual(old, ["01-01 09:00", "01-03 09:00", "01-08 09:00"])

    def test_a_rule_already_over_is_not_extended(self):
        rule = "RRULE:FREQ=DAILY;COUNT=3\nRDATE:20260108T090000Z,20260110T090000Z"
        old, new = self._split(rule, datetime(2026, 1, 10, 9, tzinfo=UTC))
        self.assertEqual(
            old, ["01-01 09:00", "01-02 09:00", "01-03 09:00", "01-08 09:00"]
        )
        self.assertEqual(new, ["01-10 09:00"])

    def test_a_floating_extra_date_is_on_the_clock_of_the_series(self):
        for name in ("America/New_York", "Asia/Tokyo"):
            with self.subTest(zone=name):
                Event.objects.all().delete()
                zone = ZoneInfo(name)
                self.first = datetime(2026, 1, 1, 9, tzinfo=zone).astimezone(UTC)
                old, new = self._split(
                    "RRULE:FREQ=DAILY;COUNT=3\nRDATE:20260109T090000,20260110T090000",
                    datetime(2026, 1, 10, 9, tzinfo=zone),
                    timezone=name,
                )
                self.assertEqual((len(old), len(new)), (4, 1))

    def test_the_new_half_moves_its_dates_along(self):
        series = self._series(
            self.first,
            "RRULE:FREQ=DAILY;UNTIL=20260106T090000Z\nEXDATE:20260105T090000Z",
        )
        slot = self.first + timedelta(days=2)

        self._edit(series, {"start": slot + timedelta(hours=1)}, slot, scope="future")

        self.assertEqual(
            self._starts(),
            ["01-01 09:00", "01-02 09:00"]
            + ["01-03 10:00", "01-04 10:00", "01-06 10:00"],
        )
