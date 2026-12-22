"""A recurrence rule costs a bounded amount of work, whatever it says."""

from datetime import UTC, datetime, timedelta
from itertools import islice

from dateutil.rrule import rrulestr
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from workspace.calendar.models import Calendar, Event
from workspace.calendar.recurrence import occurrences_in_range
from workspace.calendar.services.ics_processor import process_calendar_emails
from workspace.calendar.services.recurrence_rule import (
    MAX_RULE_TEXT,
    MAX_RULES,
    continue_after,
    last_occurrence_end,
    parse,
)
from workspace.calendar.services.rule_budget import RULE_BUDGET, Budget, meter
from workspace.common.tests.deadline import deadline

from .test_ics_processor import ICSProcessorMixin

User = get_user_model()

START = datetime(2026, 1, 5, 9, tzinfo=UTC)
MATCHES_NOTHING = "RRULE:FREQ=SECONDLY;BYSETPOS=2"
# A 29 February that is a Tuesday, at the last second of the day.
MATCHES_HARDLY_EVER = (
    "RRULE:FREQ=SECONDLY;BYMONTH=2;BYMONTHDAY=29;BYDAY=TU;"
    "BYHOUR=23;BYMINUTE=59;BYSECOND=59"
)
SECONDS = 20


class EndlessRuleTests(SimpleTestCase):
    def test_a_rule_that_matches_nothing_is_not_a_series(self):
        for rule in (
            MATCHES_NOTHING,
            "RRULE:FREQ=MINUTELY;BYSETPOS=2",
            "RRULE:FREQ=HOURLY;BYMONTH=2;BYMONTHDAY=30",
            "RRULE:FREQ=SECONDLY;BYMONTH=2;BYMONTHDAY=30;BYHOUR=3",
            "RRULE:FREQ=MINUTELY;BYYEARDAY=1;BYMONTH=2;BYHOUR=3;BYMINUTE=7",
            "\n".join([MATCHES_NOTHING] * MAX_RULES),
            f"RRULE:FREQ=SECONDLY\n{MATCHES_NOTHING.replace('RRULE', 'EXRULE')}",
            "RRULE:FREQ=SECONDLY\nEXRULE:FREQ=SECONDLY",
        ):
            with self.subTest(rule=rule), deadline(SECONDS):
                self.assertIsNone(parse(rule, START))

    def test_a_bounded_one_has_no_known_end(self):
        rule = f"{MATCHES_HARDLY_EVER};COUNT=3"

        with deadline(SECONDS):
            self.assertIsNone(
                last_occurrence_end(rule, datetime(1600, 1, 1, 9, tzinfo=UTC))
            )

    def test_a_series_too_long_to_recount_keeps_its_count_once_split(self):
        rule = "RRULE:FREQ=YEARLY;COUNT=2000"

        self.assertEqual(continue_after(rule, START, START + timedelta(days=800)), rule)

    def test_a_first_occurrence_that_takes_most_of_the_budget_is_shown(self):
        hours, minutes = ",".join(map(str, range(24))), ",".join(map(str, range(60)))
        rule = f"RRULE:FREQ=YEARLY;BYHOUR={hours};BYMINUTE={minutes}"

        self.assertEqual(next(iter(parse(rule, START))), START)

    def test_the_rules_of_a_set_share_one_budget(self):
        budget = Budget(RULE_BUDGET)
        rules = rrulestr(
            "RRULE:FREQ=DAILY;COUNT=10\nRRULE:FREQ=DAILY;COUNT=10",
            dtstart=START,
            forceset=True,
        )
        alone = Budget(RULE_BUDGET)

        list(meter(rules, budget))
        list(
            meter(
                rrulestr("RRULE:FREQ=DAILY;COUNT=10", dtstart=START, forceset=True),
                alone,
            )
        )

        self.assertEqual(RULE_BUDGET - budget.left, 2 * (RULE_BUDGET - alone.left))

    def test_more_rules_than_a_calendar_writes_are_refused(self):
        daily = "RRULE:FREQ=DAILY;COUNT=2"

        self.assertIsNotNone(parse("\n".join([daily] * MAX_RULES), START))
        self.assertIsNone(parse("\n".join([daily] * (MAX_RULES + 1)), START))

    def test_a_text_too_long_to_read_at_each_view_is_refused(self):
        dates = ",".join(["20260501T090000Z"] * (MAX_RULE_TEXT // 16))

        self.assertIsNone(parse(f"RRULE:FREQ=DAILY\nEXDATE:{dates}", START))

    def test_a_rule_dateutil_stumbles_on_is_not_a_series(self):
        for rule in ("RRULE:FREQ=YEARLY;BYEASTER=9999", "RRULE:FREQ=YEARLY;BYDAY=99MO"):
            with self.subTest(rule=rule):
                self.assertIsNone(parse(rule, START))


class OrdinaryRuleTests(SimpleTestCase):
    def test_metering_changes_no_occurrence(self):
        for rule in (
            "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
            "RRULE:FREQ=YEARLY;BYWEEKNO=1,20;BYDAY=MO",
            "RRULE:FREQ=YEARLY;BYEASTER=-2,1",
            "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            "RRULE:FREQ=MONTHLY;BYMONTHDAY=-1,15",
            "RRULE:FREQ=WEEKLY;INTERVAL=2;WKST=SU;BYDAY=TU,TH",
            "RRULE:FREQ=DAILY;BYHOUR=9,14;BYMINUTE=0,30",
            "RRULE:FREQ=HOURLY;INTERVAL=5;BYDAY=MO,WE;BYMINUTE=10,20",
            "RRULE:FREQ=MINUTELY;INTERVAL=25;BYHOUR=9,10,11",
            "RRULE:FREQ=SECONDLY;INTERVAL=40;BYMINUTE=1,2;BYHOUR=9",
            "RRULE:FREQ=DAILY;COUNT=40\nEXRULE:FREQ=WEEKLY\nRDATE:20260101T000000Z",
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
            (
                "RRULE:FREQ=HOURLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9,10,11,14,15,16;"
                "UNTIL=20301231T160000Z",
                START,
                datetime(2030, 12, 31, 16, tzinfo=UTC),
            ),
            (
                "RRULE:FREQ=MINUTELY;INTERVAL=30;BYHOUR=9,10,11;UNTIL=20280630T113000Z",
                START,
                datetime(2028, 6, 30, 11, 30, tzinfo=UTC),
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
