"""The zones a calendar body declares: read at a bounded cost, for it alone."""

from datetime import UTC, datetime

from django.test import SimpleTestCase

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
