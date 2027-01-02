"""Valid iCalendar text other calendars read, whatever its sender is fond of."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from workspace.calendar.models import Event
from workspace.calendar.services.ical_objects import (
    InvalidObject,
    parse_object,
    read_calendar,
    render_object,
    standalone,
    standalone_recurrence_id,
)
from workspace.calendar.services.recurrence_rule import same_rule

from .ics_exports import occurrence_starts
from .test_caldav import CalDavTestCase
from .test_declared_zones import zone
from .test_feed_objects import FeedTestCase
from .test_ical_objects import _ics
from .test_invitation_objects import ORGANIZER, InvitationTestCase, _itip

BOM = "\ufeff"
SINGLE = ["UID:single", "DTSTART:20260302T090000Z", "SUMMARY:Lunch"]
# What str.splitlines() breaks a line at, and RFC 5545 does not.
SEPARATORS = "\v\f\x1c\x1d\x1e\x85\u2028\u2029"

CUSTOM = "Customized Time Zone"
# UTC+1 all year round.
FIXED_ZONE = (
    f"BEGIN:VTIMEZONE\r\nTZID:{CUSTOM}\r\n"
    "BEGIN:STANDARD\r\nDTSTART:16010101T000000\r\n"
    "TZOFFSETFROM:+0100\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
    "END:VTIMEZONE"
).split("\r\n")
WEEKLY = [
    "UID:weekly",
    f"DTSTART;TZID={CUSTOM}:20260302T090000",
    f"DTEND;TZID={CUSTOM}:20260302T100000",
    "RRULE:FREQ=WEEKLY;COUNT=4",
    "SUMMARY:Weekly sync",
]


def _sequenced(sequence, uid="sequenced"):
    return [f"UID:{uid}", *SINGLE[1:], f"SEQUENCE:{sequence}"]


def _single_event(parsed):
    return Event(
        title=parsed.title,
        description=parsed.description,
        start=parsed.start,
        end=parsed.end,
        ical_extra=parsed.extra,
        recurrence_rule=parsed.rule,
    )


class ByteOrderMarkTests(SimpleTestCase):
    def test_a_leading_mark_is_not_part_of_the_calendar(self):
        text = BOM + _ics(SINGLE)
        for data in (text, text.encode()):
            with self.subTest(type=type(data).__name__):
                self.assertEqual(parse_object(data).uid, "single")
                (obj,) = read_calendar(data).objects
                self.assertEqual(obj.uid, "single")


class LineBreakTests(SimpleTestCase):
    def test_a_separator_inside_a_text_stays_in_it(self):
        for separator in SEPARATORS:
            with self.subTest(separator=ascii(separator)):
                text = f"before{separator}X-AFTER:after"
                body = _ics([*SINGLE, f"DESCRIPTION:{text}"])

                master = parse_object(body).master

                self.assertEqual(master.description, text)
                self.assertEqual(master.extra, "")

    def test_a_separator_inside_a_kept_line_goes_back_as_it_came(self):
        line = f"X-NOTE:{SEPARATORS.join('ab')}"
        master = parse_object(_ics([*SINGLE, line])).master
        self.assertEqual(master.extra, line)

        served = render_object(_single_event(master))

        self.assertEqual(parse_object(served).master.extra, line)

    def test_a_carriage_return_cannot_hide_a_line(self):
        body = _ics([*SINGLE, "X-NOTE:a\rEND:VEVENT\rBEGIN:VEVENT\rUID:forged"])

        served = render_object(_single_event(parse_object(body).master))

        self.assertNotIn("\r", served.replace("\r\n", ""))
        self.assertEqual(served.count("\nBEGIN:VEVENT"), 1)
        self.assertNotIn("\nUID:forged", served)

    def test_the_lines_of_a_rule_end_as_the_client_ends_them(self):
        lines = ["RRULE:FREQ=DAILY", "EXDATE:20260303T090000Z"]
        self.assertTrue(same_rule("\n".join(lines), "\r\n".join(lines)))


class DeclaredZoneDatesTests(SimpleTestCase):
    def _rule(self, *lines, series=WEEKLY):
        body = _ics([*series, *lines], extra_components=[FIXED_ZONE])
        return parse_object(body).master.rule.split("\n")[1:]

    def test_dates_in_a_zone_of_the_file_are_kept_as_instants(self):
        for line, expected in (
            (
                f"EXDATE;TZID={CUSTOM}:20260309T090000,20260316T090000",
                "EXDATE:20260309T080000Z,20260316T080000Z",
            ),
            (
                f'RDATE;VALUE=DATE-TIME;TZID="{CUSTOM}":20260401T090000',
                "RDATE;VALUE=DATE-TIME:20260401T080000Z",
            ),
            (
                f"RDATE;TZID={CUSTOM};VALUE=PERIOD:20260401T090000/PT1H",
                "RDATE;VALUE=PERIOD:20260401T080000Z/20260401T090000Z",
            ),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._rule(line), [expected])

    def test_a_period_across_a_clock_change_keeps_its_length(self):
        # The clocks of the zone go from 02:00 to 03:00 on 29 March 2026.
        office = zone("Office").removesuffix("\r\n").split("\r\n")
        for period, expected in (
            ("20260329T013000/PT2H", "20260329T003000Z/20260329T023000Z"),
            ("20260329T013000/20260329T043000", "20260329T003000Z/20260329T023000Z"),
            # A day is one of the calendar, whatever its hours.
            ("20260328T090000/P1D", "20260328T080000Z/20260329T070000Z"),
            ("20260328T090000/P1DT1H", "20260328T080000Z/20260329T080000Z"),
        ):
            with self.subTest(period=period):
                line = f"RDATE;TZID=Office;VALUE=PERIOD:{period}"
                body = _ics([*SINGLE, line], extra_components=[office])

                rule = parse_object(body).master.rule

                self.assertEqual(rule, f"RDATE;VALUE=PERIOD:{expected}")

    def test_dates_in_a_zone_everyone_knows_are_kept_as_written(self):
        for tzid in ("Europe/Paris", "Romance Standard Time"):
            line = f"EXDATE;TZID={tzid}:20260309T090000"
            with self.subTest(tzid=tzid):
                self.assertEqual(self._rule(line), [line])

    def test_a_day_has_no_zone_to_leave(self):
        line = f"EXDATE;TZID={CUSTOM};VALUE=DATE:20260309"
        self.assertEqual(self._rule(line), [line])

    def test_the_dates_of_an_all_day_series_stay_days(self):
        days = [
            "UID:days",
            "DTSTART;VALUE=DATE:20260302",
            "RRULE:FREQ=WEEKLY;COUNT=4",
        ]
        line = f"EXDATE;TZID={CUSTOM}:20260309T000000"
        self.assertEqual(self._rule(line, series=days), [line])

    def test_a_single_occurrence_still_names_its_slot(self):
        body = _ics(
            [
                *SINGLE,
                f"RECURRENCE-ID;RANGE=THISANDFUTURE;TZID={CUSTOM}:20260302T090000",
            ],
            extra_components=[FIXED_ZONE],
        )
        (obj,) = read_calendar(body).objects

        extra = standalone(obj).master.extra

        self.assertEqual(extra, "RECURRENCE-ID;RANGE=THISANDFUTURE:20260302T080000Z")
        self.assertEqual(
            standalone_recurrence_id(extra, ZoneInfo("Asia/Tokyo")),
            datetime(2026, 3, 2, 8, tzinfo=UTC),
        )

    def test_a_zone_too_long_to_walk_costs_its_event_alone(self):
        endless = "RRULE:FREQ=SECONDLY"
        body = _ics(
            [*SINGLE, "RRULE:FREQ=DAILY", "EXDATE;TZID=Endless:20260303T090000"],
            ["UID:other", *SINGLE[1:]],
            extra_components=[
                zone("Endless", endless, endless).removesuffix("\r\n").split("\r\n")
            ],
        )

        calendar = read_calendar(body)

        self.assertEqual([obj.uid for obj in calendar.objects], ["other"])
        self.assertEqual(calendar.unreadable, {"single"})
        with self.assertRaises(InvalidObject):
            parse_object(body.replace("UID:other", "UID:single"))


class FeedInteropTests(FeedTestCase):
    def test_a_feed_with_a_byte_order_mark_is_synced(self):
        self._sync(BOM + _ics(SINGLE))

        self.assertEqual(self._masters().get().ical_uid, "single")

    def test_a_deleted_occurrence_in_a_zone_of_the_feed_is_not_shown(self):
        self._sync(
            _ics(
                [
                    *WEEKLY,
                    f"EXDATE;TZID={CUSTOM}:20260309T090000",
                    f"RDATE;TZID={CUSTOM}:20260311T090000",
                ],
                extra_components=[FIXED_ZONE],
            )
        )

        self.assertEqual(
            occurrence_starts(self.calendar),
            [datetime(2026, 3, day, 8, tzinfo=UTC) for day in (2, 11, 16, 23)],
        )

    def test_a_date_out_of_range_costs_its_event_alone(self):
        for name, lines in (
            ("excluded", [*WEEKLY, f"EXDATE;TZID={CUSTOM}:00010101T000000"]),
            ("known zone", [*WEEKLY, "EXDATE;TZID=Asia/Tokyo:00010101T000000"]),
            ("start", ["UID:weekly", "DTSTART;TZID=Asia/Tokyo:00010101T000000"]),
            ("end", ["UID:weekly", "DTSTART:99991231T000000Z", "DURATION:P9D"]),
        ):
            with self.subTest(name):
                self._sync(_ics(lines, SINGLE, extra_components=[FIXED_ZONE]))

                self.assertTrue(self._masters().filter(ical_uid="single").exists())
                Event.objects.all().delete()

    def test_a_sequence_out_of_range_does_not_cost_the_feed(self):
        self._sync(
            _ics(
                SINGLE,
                _sequenced(10**30, "huge"),
                _sequenced(1_790_000_000_000, "stamp"),
                _sequenced(-4, "negative"),
            )
        )

        self.assertEqual(
            dict(self._masters().values_list("ical_uid", "ical_sequence")),
            {
                "single": 0,
                "huge": 2**63 - 1,
                "stamp": 1_790_000_000_000,
                "negative": 0,
            },
        )


class InvitationInteropTests(InvitationTestCase):
    def test_an_invitation_with_a_byte_order_mark_is_received(self):
        self._receive(BOM + _itip("REQUEST", [*SINGLE, ORGANIZER]))

        self.assertEqual(self._masters().get().title, "Lunch")

    def test_a_sequence_that_is_a_timestamp_orders_the_updates(self):
        first, second = 1_790_000_000_000, 1_790_000_060_000
        self._receive(_itip("REQUEST", [*_sequenced(first), ORGANIZER]))
        moved = [
            line.replace("Lunch", "Dinner") for line in [*_sequenced(second), ORGANIZER]
        ]
        self._receive(_itip("REQUEST", moved))
        self._receive(_itip("REQUEST", [*_sequenced(first), ORGANIZER]))

        event = self._masters().get()
        self.assertEqual(event.title, "Dinner")
        self.assertEqual(event.ical_sequence, second)


class CalDavInteropTests(CalDavTestCase):
    def test_a_sequence_out_of_range_is_stored(self):
        response = self.put("one.ics", _ics(_sequenced(10**30)))

        self.assertEqual(response.status_code, 201, response.content)

    def test_a_pasted_line_separator_does_not_add_up_at_each_sync(self):
        name = "pasted.ics"
        body = _ics([*SINGLE, "DESCRIPTION:one\u2028two"])
        for _ in range(2):
            response = self.put(name, body)
            self.assertIn(response.status_code, (201, 204), response.content)
            body = self.dav("GET", f"{self.calendar_path}{name}").content.decode()

        event = Event.objects.get(calendar=self.calendar, dav_name=name)
        self.assertEqual(event.description, "one\u2028two")
        self.assertEqual(event.ical_extra, "")
