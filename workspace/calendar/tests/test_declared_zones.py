"""The zones a calendar body declares: read at a bounded cost, for it alone."""

from datetime import UTC, datetime
from unittest.mock import patch

from django.test import SimpleTestCase

from workspace.calendar.services import declared_zones
from workspace.calendar.services.ical_objects import (
    InvalidObject,
    parse_object,
    read_calendar,
)
from workspace.common.tests.deadline import deadline

EU_WINTER = "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10"
EU_SUMMER = "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3"
EVERY_SECOND = "RRULE:FREQ=SECONDLY"
SECONDS = 30


def zone(tzid, winter=EU_WINTER, summer=EU_SUMMER, start="16010101T020000", offset=1):
    standard, daylight = f"+{offset:02d}00", f"+{offset + 1:02d}00"
    return (
        f"BEGIN:VTIMEZONE\r\nTZID:{tzid}\r\n"
        f"BEGIN:STANDARD\r\nDTSTART:{start}\r\n{winter}\r\n"
        f"TZOFFSETFROM:{daylight}\r\nTZOFFSETTO:{standard}\r\nEND:STANDARD\r\n"
        f"BEGIN:DAYLIGHT\r\nDTSTART:{start}\r\n{summer}\r\n"
        f"TZOFFSETFROM:{standard}\r\nTZOFFSETTO:{daylight}\r\nEND:DAYLIGHT\r\n"
        "END:VTIMEZONE\r\n"
    )


def event(uid, start):
    return (
        f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART{start}\r\nSUMMARY:Lunch\r\nEND:VEVENT\r\n"
    )


def body(*components):
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//y//EN\r\n"
        f"{''.join(components)}END:VCALENDAR\r\n"
    ).encode()


def starts(calendar):
    return {obj.uid: obj.master.start for obj in calendar.objects}


class DeclaredZoneTests(SimpleTestCase):
    def test_a_zone_that_changes_every_second_costs_its_events_alone(self):
        text = body(
            zone("Endless", EVERY_SECOND, EVERY_SECOND, start="19700101T000000"),
            event("utc", ":20260301T090000Z"),
            event("first", ";TZID=Endless:20260301T090000"),
            event("second", ";TZID=Endless:20260401T090000"),
        )

        with deadline(SECONDS):
            calendar = read_calendar(text)

        self.assertEqual(starts(calendar), {"utc": datetime(2026, 3, 1, 9, tzinfo=UTC)})
        self.assertEqual(calendar.unreadable, {"first", "second"})

    def test_a_client_is_told_its_object_cannot_be_read(self):
        text = body(
            zone("Endless", "RRULE:FREQ=SECONDLY;BYSETPOS=2", EVERY_SECOND),
            event("one", ";TZID=Endless:20260301T090000"),
        )

        with deadline(SECONDS), self.assertRaises(InvalidObject):
            parse_object(text)

    def test_a_dense_zone_is_not_read_again_for_each_event_without_a_bound(self):
        hourly = "RRULE:FREQ=HOURLY;UNTIL=20270101T000000Z"
        text = body(
            zone("Dense", hourly, hourly, start="20150101T000000"),
            *[
                event(f"e{i}", f";TZID=Dense:20260301T09{i // 60:02d}{i % 60:02d}")
                for i in range(2000)
            ],
        )

        with deadline(SECONDS):
            calendar = read_calendar(text)

        self.assertTrue(calendar.unreadable)

    def test_a_zone_that_matches_no_day_costs_a_bounded_time(self):
        never = "RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30"
        rules = "".join(
            f"BEGIN:STANDARD\r\nDTSTART:16010101T020000\r\n{never}\r\n"
            "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
            for _ in range(declared_zones.MAX_RULES)
        )
        text = body(
            *[
                f"BEGIN:VTIMEZONE\r\nTZID:Never {n}\r\n{rules}END:VTIMEZONE\r\n"
                for n in range(20)
            ],
            *[event(f"e{n}", f";TZID=Never {n}:20260301T090000") for n in range(20)],
        )

        with patch.object(declared_zones, "SECONDS", 1), deadline(SECONDS):
            calendar = read_calendar(text)

        self.assertIn("e19", calendar.unreadable)

    def test_a_zone_whose_rules_never_move_on_is_not_walked(self):
        for added in (
            ";INTERVAL=0",
            ";INTERVAL=-1",
            "\r\nEXRULE:FREQ=SECONDLY",
        ):
            with self.subTest(added=added), deadline(5):
                calendar = read_calendar(
                    body(
                        zone("Odd", EU_WINTER + added, EU_SUMMER + added),
                        event("one", ";TZID=Odd:20260301T090000"),
                    )
                )

                self.assertEqual(calendar.unreadable, {"one"})

    def test_the_zones_outlook_writes_are_read(self):
        names = [f"Office {number}" for number in range(20)]
        text = body(
            *[zone(name) for name in names],
            *[event(name, f";TZID={name}:20260701T090000") for name in names],
            event("winter", ";TZID=Office 1:20260101T090000"),
        )

        calendar = read_calendar(text)

        self.assertEqual(
            starts(calendar),
            {name: datetime(2026, 7, 1, 7, tzinfo=UTC) for name in names}
            | {"winter": datetime(2026, 1, 1, 8, tzinfo=UTC)},
        )

    def test_a_rule_that_names_a_week_by_its_days_is_read(self):
        summer = "RRULE:FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=25,26,27,28,29,30,31;BYDAY=SU"
        calendar = read_calendar(
            body(
                zone("Office", summer=summer),
                event("july", ";TZID=Office:20260701T090000"),
            )
        )

        self.assertEqual(
            starts(calendar), {"july": datetime(2026, 7, 1, 7, tzinfo=UTC)}
        )

    def test_a_zone_serves_the_body_that_declares_it_only(self):
        read_calendar(
            body(
                zone("Custom", offset=9),
                event("tokyo", ";TZID=Custom:20260101T090000"),
            )
        )

        calendar = read_calendar(
            body(zone("Custom"), event("paris", ";TZID=Custom:20260101T090000"))
        )

        self.assertEqual(
            starts(calendar), {"paris": datetime(2026, 1, 1, 8, tzinfo=UTC)}
        )
