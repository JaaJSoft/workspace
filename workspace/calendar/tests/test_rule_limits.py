"""A recurrence rule costs a bounded amount of work, whatever it says."""

from datetime import UTC, datetime, timedelta
from itertools import islice
from types import SimpleNamespace

from dateutil.rrule import rrulestr
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from workspace.calendar.models import Calendar, Event
from workspace.calendar.recurrence import next_occurrences_after, occurrences_in_range
from workspace.calendar.services.ics_processor import process_calendar_emails
from workspace.calendar.services.recurrence_rule import (
    MAX_RULE_TEXT,
    MAX_RULES,
    MAX_YEARS,
    continue_after,
    last_occurrence_end,
    parse,
)
from workspace.common.tests.deadline import deadline

from .test_ics_processor import ICSProcessorMixin

User = get_user_model()

START = datetime(2026, 1, 5, 9, tzinfo=UTC)
MATCHES_NOTHING = "RRULE:FREQ=SECONDLY;BYSETPOS=2"
NO_SUCH_DAY = "RRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30"
# A 29 February that is a Tuesday.
MATCHES_HARDLY_EVER = "RRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=29;BYDAY=TU"
SECONDS = 20


def numbers(*bounds):
    return ",".join(map(str, range(*bounds)))


class EndlessRuleTests(SimpleTestCase):
    def test_a_rule_that_matches_nothing_is_not_a_series(self):
        for rule in (
            MATCHES_NOTHING,
            "RRULE:FREQ=MINUTELY;BYSETPOS=2",
            "RRULE:FREQ=HOURLY;BYMONTH=2;BYMONTHDAY=30",
            "RRULE:FREQ=SECONDLY;BYMONTH=2;BYMONTHDAY=30;BYHOUR=3",
            "RRULE:FREQ=MINUTELY;BYYEARDAY=1;BYMONTH=2;BYHOUR=3;BYMINUTE=7",
            "\n".join([MATCHES_NOTHING] * MAX_RULES),
            NO_SUCH_DAY,
            "\n".join([NO_SUCH_DAY] * MAX_RULES),
        ):
            with self.subTest(rule=rule), deadline(SECONDS):
                self.assertIsNone(parse(rule, START))

    def test_a_rule_that_hardly_ever_matches_is_walked_to_its_end(self):
        with deadline(SECONDS):
            end = last_occurrence_end(
                f"{MATCHES_HARDLY_EVER};COUNT=3", datetime(1600, 1, 1, 9, tzinfo=UTC)
            )

        self.assertEqual(end, datetime(1656, 2, 29, 9, tzinfo=UTC))

    def test_a_series_is_not_walked_past_what_a_calendar_shows(self):
        rare = f"{MATCHES_HARDLY_EVER};COUNT=2000"
        master = SimpleNamespace(
            start=START,
            end=None,
            all_day=False,
            timezone="",
            recurrence_rule=MATCHES_HARDLY_EVER,
        )

        listed = list(next_occurrences_after(master, START))

        self.assertEqual(listed[0], datetime(2028, 2, 29, 9, tzinfo=UTC))
        self.assertLessEqual(listed[-1].year, START.year + MAX_YEARS)
        # No bound rather than one before its end.
        self.assertIsNone(last_occurrence_end(rare, START))
        # The split only walks up to the cut.
        self.assertIn(
            "COUNT=1999", continue_after(rare, START, START + timedelta(days=2000))
        )

    def test_what_is_excluded_is_not_walked_any_further(self):
        rare = f"{MATCHES_HARDLY_EVER};COUNT=2000"
        dates = [f"{date:%Y%m%dT%H%M%SZ}" for date in rrulestr(rare, dtstart=START)]
        rule = f"{rare}\nEXDATE:{','.join(dates[1:])}"

        self.assertEqual(next(iter(parse(rule, START))).year, 2028)
        # Its end is only known once every excluded date has been gone through.
        self.assertIsNone(last_occurrence_end(rule, START))
        self.assertIsNone(parse(f"{rule},{dates[0]}", START))

    def test_a_long_series_is_recounted_once_split(self):
        self.assertEqual(
            continue_after(
                "RRULE:FREQ=YEARLY;COUNT=900", START, START + timedelta(days=800)
            ),
            "RRULE:FREQ=YEARLY;COUNT=897",
        )

    def test_a_series_left_without_an_occurrence_stays_one(self):
        # Not a plain event: it would show on a day that was excluded.
        for rule in (
            "RRULE:FREQ=DAILY;UNTIL=20250101T000000Z",
            "RRULE:FREQ=DAILY;COUNT=1\nEXDATE:20260105T090000Z",
        ):
            with self.subTest(rule=rule):
                self.assertEqual(list(parse(rule, START)), [])

    def test_a_rule_counted_down_to_nothing_leaves_the_other_dates(self):
        rule = "RRULE:FREQ=DAILY;COUNT=0\nRDATE:20260301T090000Z"

        self.assertEqual(
            list(parse(rule, START)), [datetime(2026, 3, 1, 9, tzinfo=UTC)]
        )

    def test_a_rule_too_dense_to_be_a_calendar_s_is_refused(self):
        for rule in (
            "RRULE:FREQ=HOURLY;INTERVAL=5",
            "RRULE:FREQ=MINUTELY;COUNT=2",
            "rrule:freq=secondly",
            f"RRULE:FREQ=DAILY;BYHOUR={numbers(24)};BYMINUTE=0,30",
            f"RRULE:FREQ=YEARLY;BYMINUTE={numbers(60)}",
            f"RRULE:FREQ=DAILY;BYMONTHDAY={numbers(40, 9000)}",
            f"RRULE:FREQ=MONTHLY;BYDAY=MO;BYSETPOS={numbers(1, 40)}",
            "RRULE:FREQ=DAILY;BYHOUR=9,14;BYSETPOS=1",
            "RRULE:FREQ=WEEKLY\nRRULE:FREQ=HOURLY",
        ):
            with self.subTest(rule=rule[:60]):
                self.assertIsNone(parse(rule, START))

    def test_no_rule_gets_past_what_reads_it(self):
        # dateutil splits a text on any space, and knows parts and properties icalendar does not.
        for rule in (
            "FREQ=SECONDLY;COUNT=2",
            "RRULE:FREQ=DAILY;BYEASTER=0",
            "DTSTART:20260101T000000Z FREQ=SECONDLY",
            "RRULE:FREQ=DAILY;COUNT=2\nEXRULE:FREQ=SECONDLY",
            "RRULE:COUNT=2",
        ):
            with self.subTest(rule=rule), deadline(SECONDS):
                self.assertIsNone(parse(rule, START))

    def test_a_rule_without_its_name_is_read(self):
        self.assertEqual(
            list(parse("FREQ=DAILY;COUNT=2", START)), [START, START + timedelta(days=1)]
        )

    def test_what_icalendar_leaves_out_of_a_rule_is_not_walked(self):
        for rule in (
            "RRULE:FREQ=DAILY;COUNT=2 RRULE:FREQ=SECONDLY",
            "RRULE:FREQ=DAILY;X-A=1 FREQ=SECONDLY",
        ):
            with self.subTest(rule=rule):
                self.assertEqual(
                    list(islice(parse(rule, START), 2)),
                    [START, START + timedelta(days=1)],
                )

    def test_more_rules_than_a_calendar_writes_are_refused(self):
        daily = "RRULE:FREQ=DAILY;COUNT=2"

        self.assertIsNotNone(parse("\n".join([daily] * MAX_RULES), START))
        self.assertIsNone(parse("\n".join([daily] * (MAX_RULES + 1)), START))

    def test_a_text_too_long_to_read_at_each_view_is_refused(self):
        dates = ",".join(["20260501T090000Z"] * (MAX_RULE_TEXT // 16))

        self.assertIsNone(parse(f"RRULE:FREQ=DAILY\nEXDATE:{dates}", START))

    def test_a_rule_dateutil_stumbles_on_is_not_a_series(self):
        self.assertIsNone(parse("RRULE:FREQ=YEARLY;BYDAY=99MO", START))


class OrdinaryRuleTests(SimpleTestCase):
    def test_reading_a_rule_first_changes_no_occurrence(self):
        for rule in (
            "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
            "RRULE:FREQ=YEARLY;BYWEEKNO=1,20;BYDAY=MO",
            "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            "RRULE:FREQ=MONTHLY;BYMONTHDAY=-1,15",
            "RRULE:FREQ=WEEKLY;INTERVAL=2;WKST=SU;BYDAY=TU,TH",
            "RRULE:FREQ=DAILY;BYHOUR=9,14;BYMINUTE=0,30",
            f"RRULE:FREQ=WEEKLY;BYDAY=MO,WE;BYHOUR={numbers(24)}",
            "RRULE:FREQ=DAILY;COUNT=40\nRRULE:FREQ=MONTHLY\nRDATE:20260101T000000Z",
        ):
            with self.subTest(rule=rule):
                expected = rrulestr(rule, dtstart=START, forceset=True)

                self.assertEqual(
                    list(islice(parse(rule, START), 200)),
                    list(islice(expected, 200)),
                )

    def test_a_long_history_is_walked_to_its_end(self):
        for rule, start, last in (
            (
                "RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR;UNTIL=20451229T090000Z",
                START,
                datetime(2045, 12, 29, 9, tzinfo=UTC),
            ),
            (
                "RRULE:FREQ=YEARLY;BYMONTH=7;BYMONTHDAY=14;UNTIL=20260714T000000Z",
                datetime(1604, 7, 14, tzinfo=UTC),
                datetime(2026, 7, 14, tzinfo=UTC),
            ),
        ):
            with self.subTest(rule=rule):
                self.assertEqual(last_occurrence_end(rule, start), last)


class HostileRuleReachesTheCalendarTests(ICSProcessorMixin, TestCase):
    def _invite(self, rule, start="20260301T090000Z"):
        message = self._create_mail_with_ics(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//y//EN\r\n"
            "METHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:endless@example.com\r\n"
            f"DTSTAMP:20260101T000000Z\r\nDTSTART:{start}\r\n{rule}\r\n"
            "SUMMARY:Lunch\r\nORGANIZER:mailto:someone@example.com\r\n"
            "ATTENDEE:mailto:bob@test.com\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        process_calendar_emails([message])
        return Event.objects.get(ical_uid="endless@example.com")

    def test_an_emailed_rule_that_matches_nothing_leaves_a_plain_event(self):
        with deadline(SECONDS):
            event = self._invite(MATCHES_NOTHING)

        self.assertFalse(event.is_recurring)

    def test_an_emailed_rule_that_hardly_ever_matches_leaves_the_calendar_readable(
        self,
    ):
        start = datetime(2026, 12, 1, tzinfo=UTC)
        with deadline(SECONDS):
            event = self._invite(MATCHES_HARDLY_EVER, start="16000101T090000Z")
            shown = list(occurrences_in_range(event, start, start + timedelta(days=30)))

        self.assertEqual(shown, [])

    def test_a_posted_rule_that_matches_nothing_is_refused(self):
        user = User.objects.create_user(username="alice", password="pw12345678")
        calendar = Calendar.objects.create(name="Work", owner=user)
        client = APIClient()
        client.force_login(user)

        with deadline(SECONDS):
            response = client.post(
                "/api/v1/events",
                {
                    "calendar": str(calendar.uuid),
                    "title": "Lunch",
                    "start": "2026-01-01T00:00:00Z",
                    "end": "2026-01-01T01:00:00Z",
                    "recurrence_rule": MATCHES_NOTHING,
                },
                format="json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("recurrence_rule", response.json())
