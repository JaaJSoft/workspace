from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from workspace.calendar.services import recurrence_rule as rr

# As many occurrences as a rule may have: one an hour.
DENSE = f"RRULE:FREQ=DAILY;BYHOUR={','.join(map(str, range(24)))}"


class ParseTests(SimpleTestCase):
    def test_blank_rule_is_not_a_series(self):
        self.assertIsNone(rr.parse("", datetime(2026, 1, 6, 10, tzinfo=UTC)))

    def test_unparseable_rule_returns_none_instead_of_raising(self):
        # A malformed rule must never 500 a calendar view.
        self.assertIsNone(
            rr.parse("RRULE:FREQ=NONSENSE", datetime(2026, 1, 6, 10, tzinfo=UTC))
        )

    def test_unparseable_rule_error_message_is_scrubbed_before_logging(self):
        # The parser's own exception can echo back attacker-controlled
        # substrings from the rule text; logging it unscrubbed is a log
        # injection vector (CWE-117) even though rule_text itself is scrubbed.
        hostile = ValueError("bad token\r\nFAKE-LOG-LINE: admin logged in")
        with patch(
            "workspace.calendar.services.recurrence_rule.rrulestr",
            side_effect=hostile,
        ):
            with self.assertLogs(
                "workspace.calendar.services.recurrence_rule", level="WARNING"
            ) as cm:
                self.assertIsNone(
                    rr.parse("RRULE:FREQ=DAILY", datetime(2026, 1, 6, 10, tzinfo=UTC))
                )
        self.assertEqual(len(cm.output), 1)
        self.assertNotIn("\r", cm.output[0])
        self.assertNotIn("\n", cm.output[0])
        self.assertIn("FAKE-LOG-LINE", cm.output[0])

    def test_full_grammar_is_honoured(self):
        rule = (
            "RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=5\n"
            "RDATE:20260401T090000Z\n"
            "EXDATE:20260310T100000Z"
        )
        occurrences = list(rr.parse(rule, datetime(2026, 1, 6, 10, tzinfo=UTC)))
        self.assertEqual(
            [o.date().isoformat() for o in occurrences],
            ["2026-01-13", "2026-02-10", "2026-04-01", "2026-04-14", "2026-05-12"],
        )


class LastOccurrenceEndTests(SimpleTestCase):
    def setUp(self):
        self.dtstart = datetime(2026, 1, 6, 10, tzinfo=UTC)

    def test_infinite_rule_has_no_bound(self):
        self.assertIsNone(rr.last_occurrence_end("RRULE:FREQ=DAILY", self.dtstart))

    def test_until_rule_is_bounded(self):
        end = rr.last_occurrence_end(
            "RRULE:FREQ=DAILY;UNTIL=20260110T100000Z", self.dtstart
        )
        self.assertEqual(end, datetime(2026, 1, 10, 10, tzinfo=UTC))

    def test_count_rule_is_bounded_without_flattening_the_rule(self):
        end = rr.last_occurrence_end("RRULE:FREQ=DAILY;COUNT=3", self.dtstart)
        self.assertEqual(end, datetime(2026, 1, 8, 10, tzinfo=UTC))

    def test_bound_is_the_end_of_the_last_occurrence_not_its_start(self):
        # This is what makes the value a safe upper bound for overlap
        # pruning: an occurrence starting before a window can still run
        # into it.
        end = rr.last_occurrence_end(
            "RRULE:FREQ=DAILY;COUNT=3", self.dtstart, duration=timedelta(hours=2)
        )
        self.assertEqual(end, datetime(2026, 1, 8, 12, tzinfo=UTC))

    def test_one_unbounded_rule_makes_the_whole_set_unbounded(self):
        rule = "RRULE:FREQ=DAILY;COUNT=3\nRRULE:FREQ=WEEKLY"
        self.assertIsNone(rr.last_occurrence_end(rule, self.dtstart))

    def test_hostile_rule_degrades_to_a_loose_bound_instead_of_hanging(self):
        rule = f"{DENSE};UNTIL=20990101T000000Z"
        end = rr.last_occurrence_end(rule, self.dtstart)
        # Not the exact last occurrence, but never earlier than it.
        self.assertEqual(end, datetime(2099, 1, 1, tzinfo=UTC))

    def test_mixed_count_and_until_rrules_never_underestimate(self):
        # The COUNT-only line's true last occurrence lands centuries past
        # 2026-02-01, the largest literal UNTIL in the rule. Reporting that literal would be an under-estimate; None
        # (unbounded) is the only answer that is never earlier than the
        # truth.
        rule = f"{DENSE};COUNT=10000000\nRRULE:FREQ=YEARLY;UNTIL=20260201T000000Z"
        self.assertIsNone(rr.last_occurrence_end(rule, self.dtstart))

    def test_the_bound_is_not_before_the_end_the_expansion_gives(self):
        # Paris skips an hour on 31 March 2030 at 01:00 UTC. An occurrence
        # keeps its length across it, so it ends an hour later on the clock.
        end = rr.last_occurrence_end(
            "RRULE:FREQ=WEEKLY;COUNT=2",
            datetime(2030, 3, 24, 0, tzinfo=UTC),
            timedelta(hours=3),
            ZoneInfo("Europe/Paris"),
        )
        self.assertEqual(end, datetime(2030, 3, 31, 3, tzinfo=UTC))


class SimpleRoundTripTests(SimpleTestCase):
    def test_to_simple_round_trips(self):
        self.assertEqual(
            rr.to_simple("RRULE:FREQ=DAILY;INTERVAL=2"),
            {"frequency": "daily", "interval": 2, "until": None},
        )

    def test_to_simple_refuses_anything_the_picker_cannot_express(self):
        # None is what puts the web UI into read-only mode. Erring strict
        # here is what stops a phone-authored rule being silently dropped
        # on the next save from the web modal.
        for rule in (
            "RRULE:FREQ=MONTHLY;BYDAY=2TU",
            "RRULE:FREQ=DAILY;COUNT=5",
            "RRULE:FREQ=DAILY\nRDATE:20260401T090000Z",
            "RRULE:FREQ=DAILY\nRRULE:FREQ=WEEKLY",
        ):
            with self.subTest(rule=rule):
                self.assertIsNone(rr.to_simple(rule))


class TruncateBeforeTests(SimpleTestCase):
    DTSTART = datetime(2026, 1, 1, 9, tzinfo=UTC)

    def _cut(self, rule, instant, tz=None, **kwargs):
        return rr.truncate_before(rule, self.DTSTART, instant, tz, **kwargs)

    def test_until_names_the_last_occurrence_kept(self):
        for rule in (
            "RRULE:FREQ=WEEKLY",
            "RRULE:FREQ=WEEKLY;UNTIL=20261231T000000Z",
            # RFC 5545 forbids COUNT beside UNTIL.
            "RRULE:FREQ=WEEKLY;COUNT=10",
        ):
            with self.subTest(rule=rule):
                self.assertEqual(
                    self._cut(rule, datetime(2026, 1, 22, 9, tzinfo=UTC)),
                    "RRULE:FREQ=WEEKLY;UNTIL=20260115T090000Z",
                )

    def test_a_rule_without_its_property_name_is_cut_too(self):
        self.assertEqual(
            self._cut("FREQ=WEEKLY;COUNT=10", datetime(2026, 1, 22, 9, tzinfo=UTC)),
            "RRULE:FREQ=WEEKLY;UNTIL=20260115T090000Z",
        )

    def test_a_rule_over_before_the_cut_keeps_its_own_end(self):
        cut = datetime(2026, 1, 10, 9, tzinfo=UTC)
        extra = "RDATE:20260108T090000Z,20260110T090000Z"
        for bound in ("COUNT=3", "UNTIL=20260103T090000Z"):
            with self.subTest(bound=bound):
                rule = self._cut(f"RRULE:FREQ=DAILY;{bound}\n{extra}", cut)
                self.assertEqual(
                    rule, f"RRULE:FREQ=DAILY;{bound}\nRDATE:20260108T090000Z"
                )
                days = [day.day for day in rr.parse(rule, self.DTSTART)]
                self.assertEqual(days, [1, 2, 3, 8])

    def test_dates_from_the_cut_on_are_dropped(self):
        result = self._cut(
            "RRULE:FREQ=WEEKLY\nRDATE:20260401T100000Z,20260601T100000Z",
            datetime(2026, 5, 1, 9, tzinfo=UTC),
        )
        self.assertIn("RDATE:20260401T100000Z", result)
        self.assertNotIn("20260601T100000Z", result)

    def test_a_date_with_a_tzid_is_compared_in_that_zone(self):
        # 09:00 in New York on 1 April is 13:00 UTC, whatever the digits say.
        rule = "RRULE:FREQ=WEEKLY\nRDATE;TZID=America/New_York:20260401T090000"
        extra = "RDATE;TZID=America/New_York:20260401T090000"
        self.assertIn(extra, self._cut(rule, datetime(2026, 4, 1, 18, tzinfo=UTC)))
        self.assertNotIn(
            "RDATE", self._cut(rule, datetime(2026, 4, 1, 12, 30, tzinfo=UTC))
        )

    def test_a_floating_date_is_read_on_the_clock_of_the_series(self):
        rule = "RRULE:FREQ=WEEKLY\nRDATE:20260110T090000"
        for name, kept_until in (
            ("America/New_York", datetime(2026, 1, 10, 14, tzinfo=UTC)),
            ("Asia/Tokyo", datetime(2026, 1, 10, 0, tzinfo=UTC)),
        ):
            with self.subTest(zone=name):
                zone = ZoneInfo(name)
                self.assertNotIn("RDATE", self._cut(rule, kept_until, zone))
                self.assertIn(
                    "RDATE:20260110T090000",
                    self._cut(rule, kept_until + timedelta(minutes=1), zone),
                )


class DescribeTests(SimpleTestCase):
    def test_common_patterns_read_as_english(self):
        self.assertEqual(rr.describe("RRULE:FREQ=WEEKLY"), "Every week")
        self.assertEqual(rr.describe("RRULE:FREQ=DAILY;INTERVAL=3"), "Every 3 days")

    def test_simple_until_reads_as_a_date(self):
        rule = "RRULE:FREQ=WEEKLY;UNTIL=20260301T000000Z"
        self.assertEqual(rr.describe(rule), "Every week, until 1 March 2026")

    def test_ordinal_byday_reads_as_english(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=2TU"),
            "Every 2nd Tuesday of the month",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=1MO"),
            "Every 1st Monday of the month",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=3WE"),
            "Every 3rd Wednesday of the month",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=4TH"),
            "Every 4th Thursday of the month",
        )

    def test_ordinal_byday_negative_one_reads_as_last(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=-1FR"),
            "Every last Friday of the month",
        )

    def test_ordinal_byday_still_disqualifies_the_picker(self):
        # describe() got smarter; to_simple() must not, or the picker could
        # overwrite a rule it cannot represent on the next save.
        self.assertIsNone(rr.to_simple("RRULE:FREQ=MONTHLY;BYDAY=2TU"))

    def test_byday_weekday_set_reads_as_english(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR"),
            "Every week on Mon, Wed and Fri",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=WEEKLY;BYDAY=MO"),
            "Every week on Mon",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=WEEKLY;BYDAY=MO,TU"),
            "Every week on Mon and Tue",
        )

    def test_byday_weekday_set_keeps_the_interval_phrasing(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;INTERVAL=2"),
            "Every 2 weeks on Mon, Wed and Fri",
        )

    def test_bymonthday_reads_as_english(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYMONTHDAY=15"), "Monthly on day 15"
        )

    def test_bymonthday_negative_one_reads_as_last_day(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYMONTHDAY=-1"), "Monthly on the last day"
        )

    def test_bymonthday_keeps_the_interval_phrasing(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYMONTHDAY=15;INTERVAL=3"),
            "Every 3 months on day 15",
        )

    def test_count_tail_is_appended(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=5"),
            "Every 2nd Tuesday of the month, for 5 occurrences",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=1"),
            "Every 2nd Tuesday of the month, for 1 occurrence",
        )

    def test_until_tail_is_appended(self):
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYDAY=2TU;UNTIL=20260301T000000Z"),
            "Every 2nd Tuesday of the month, until 1 March 2026",
        )
        self.assertEqual(
            rr.describe("RRULE:FREQ=MONTHLY;BYMONTHDAY=15;UNTIL=20260301T000000Z"),
            "Monthly on day 15, until 1 March 2026",
        )

    def test_by_qualified_rules_still_disqualify_the_picker(self):
        for rule in (
            "RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=5",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR",
            "RRULE:FREQ=MONTHLY;BYMONTHDAY=15",
        ):
            with self.subTest(rule=rule):
                self.assertIsNone(rr.to_simple(rule))

    def test_unknown_rule_falls_back_to_the_raw_text(self):
        # An honest fallback beats a confident mistranslation: the user
        # sees a rule they cannot edit here, not a wrong summary.
        rule = "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU"
        self.assertEqual(rr.describe(rule), rule)

    def test_count_and_until_together_is_malformed_and_falls_back(self):
        # RFC 5545 forbids COUNT and UNTIL on the same RRULE line.
        rule = "RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=5;UNTIL=20260301T000000Z"
        self.assertEqual(rr.describe(rule), rule)

    def test_mixed_ordinal_byday_falls_back(self):
        # Two ordinal weekdays in one clause ("the 1st and 3rd Monday") isn't
        # a shape this phrases.
        rule = "RRULE:FREQ=MONTHLY;BYDAY=1MO,3MO"
        self.assertEqual(rr.describe(rule), rule)

    def test_bysetpos_and_bymonth_fall_back(self):
        for rule in (
            "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
            "RRULE:FREQ=MONTHLY;BYDAY=TU;BYSETPOS=2",
        ):
            with self.subTest(rule=rule):
                self.assertEqual(rr.describe(rule), rule)

    def test_multiline_rule_falls_back(self):
        rule = "RRULE:FREQ=MONTHLY;BYDAY=2TU\nRDATE:20260401T090000Z"
        self.assertEqual(rr.describe(rule), rule)


class SimpleSteppingTests(SimpleTestCase):
    def test_fixed_step_rules_are_anchorable(self):
        self.assertTrue(rr.is_simple_stepping("RRULE:FREQ=DAILY;INTERVAL=2"))
        self.assertTrue(rr.is_simple_stepping("RRULE:FREQ=WEEKLY"))

    def test_by_parts_and_calendar_stepping_are_not(self):
        # The dtstart re-anchoring optimization assumes fixed timedelta
        # steps; these rules break that assumption.
        for rule in (
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR",
            "RRULE:FREQ=MONTHLY",
            "RRULE:FREQ=DAILY\nRDATE:20260401T090000Z",
            # COUNT is measured from dtstart: re-anchoring dtstart forward
            # would fabricate occurrences past the series' real end.
            "RRULE:FREQ=DAILY;COUNT=10",
        ):
            with self.subTest(rule=rule):
                self.assertFalse(rr.is_simple_stepping(rule))


class SimpleSteppingFrequencyTests(SimpleTestCase):
    def test_extracts_frequency_and_interval(self):
        self.assertEqual(
            rr.simple_stepping_frequency("RRULE:FREQ=DAILY;INTERVAL=3"),
            ("daily", 3),
        )
        self.assertEqual(
            rr.simple_stepping_frequency("RRULE:FREQ=WEEKLY"), ("weekly", 1)
        )

    def test_invalid_interval_returns_none(self):
        self.assertIsNone(rr.simple_stepping_frequency("RRULE:FREQ=DAILY;INTERVAL=abc"))


class ClientCorpusTests(SimpleTestCase):
    """Rule shapes captured from real clients must all be parseable.

    Every rule below is a shape a real calendar client emits. This is the
    test that makes CalDAV interop possible: our engine has to parse each
    one and produce a usable bound (or a confirmed infinity) without
    raising, regardless of how exotic the BYxxx combination is. Whether the
    stored text matches the client's byte-for-byte is asserted separately,
    where the storage layer exists to check it against.
    """

    CORPUS = [
        "RRULE:FREQ=DAILY",
        "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,TH",
        "RRULE:FREQ=MONTHLY;BYDAY=2TU",
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=-1",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
        "RRULE:FREQ=WEEKLY;WKST=SU;COUNT=12;BYDAY=MO",
        "RRULE:FREQ=MONTHLY;BYSETPOS=-1;BYDAY=MO,TU,WE,TH,FR",
        "RRULE:FREQ=DAILY;UNTIL=20261231T235959Z",
        "RRULE:FREQ=DAILY;INTERVAL=2\nRDATE:20260401T090000Z",
        # RFC 5545 3.3.10 requires a DATE UNTIL when DTSTART is a DATE, so
        # this is what every client emits for a bounded all-day series.
        "RRULE:FREQ=DAILY;UNTIL=20261231",
        "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE;TZID=America/New_York:20260501T090000",
        "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE;VALUE=DATE:20260601",
        "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE;VALUE=PERIOD:20260401T090000Z/PT1H",
    ]

    def test_every_corpus_rule_parses(self):
        dtstart = datetime(2026, 1, 6, 10, tzinfo=UTC)
        for rule in self.CORPUS:
            with self.subTest(rule=rule):
                self.assertIsNotNone(rr.parse(rule, dtstart))

    def test_every_corpus_rule_yields_a_bound_or_infinity_without_error(self):
        dtstart = datetime(2026, 1, 6, 10, tzinfo=UTC)
        for rule in self.CORPUS:
            with self.subTest(rule=rule):
                rr.last_occurrence_end(rule, dtstart, timedelta(hours=1))


class _StubEvent:
    """Minimal duck-typed stand-in for Event.

    ``apply_rule`` reads/writes ``recurrence_rule``, ``is_recurring``,
    ``recurrence_until``, ``start``, ``end`` and ``timezone``.
    """

    def __init__(self, start, end=None, timezone=""):
        self.start = start
        self.end = end
        self.timezone = timezone
        self.recurrence_rule = ""
        self.is_recurring = False
        self.recurrence_until = None


class ApplyRuleTests(SimpleTestCase):
    def test_sets_all_three_fields_coherently(self):
        event = _StubEvent(
            start=datetime(2026, 1, 6, 10, tzinfo=UTC),
            end=datetime(2026, 1, 6, 11, tzinfo=UTC),
        )
        rr.apply_rule(event, "RRULE:FREQ=DAILY;COUNT=3")
        self.assertEqual(event.recurrence_rule, "RRULE:FREQ=DAILY;COUNT=3")
        self.assertTrue(event.is_recurring)
        self.assertEqual(event.recurrence_until, datetime(2026, 1, 8, 11, tzinfo=UTC))

    def test_clearing_the_rule_clears_the_bound(self):
        event = _StubEvent(start=datetime(2026, 1, 6, 10, tzinfo=UTC))
        rr.apply_rule(event, "RRULE:FREQ=DAILY;COUNT=3")
        rr.apply_rule(event, "")
        self.assertEqual(event.recurrence_rule, "")
        self.assertFalse(event.is_recurring)
        self.assertIsNone(event.recurrence_until)

    def test_complex_rule_still_marks_the_event_recurring(self):
        # A BYDAY rule falls outside to_simple()'s FREQ/INTERVAL/UNTIL shape,
        # but that must never affect is_recurring - only the picker's own
        # read-only fallback depends on to_simple().
        event = _StubEvent(start=datetime(2026, 1, 6, 10, tzinfo=UTC))
        rr.apply_rule(event, "RRULE:FREQ=MONTHLY;BYDAY=2TU")
        self.assertTrue(event.is_recurring)


class LazyFailureTests(SimpleTestCase):
    """A rruleset that only breaks on iteration must break inside parse().

    ``rrulestr`` assembles RDATEs and the RRULE stream without checking they
    are comparable, so the TypeError lands on the first iteration - in
    whatever view happened to expand the series, long after every guard.
    """

    DTSTART = datetime(2026, 1, 6, 10, tzinfo=UTC)

    def _instants(self, rule, cap=40):
        out = []
        for occurrence in rule:
            out.append(occurrence.astimezone(UTC))
            if len(out) >= cap:
                break
        return out

    def test_floating_rdate_against_an_aware_series_is_iterable(self):
        rule = rr.parse("RRULE:FREQ=WEEKLY\nRDATE:20260501T090000", self.DTSTART)
        self.assertIsNotNone(rule)
        self.assertIn(datetime(2026, 5, 1, 9, tzinfo=UTC), self._instants(rule))

    def test_floating_rdate_is_read_as_wall_clock_in_the_series_zone(self):
        # 09:00 Paris on 1 May is 07:00Z (CEST), not 09:00Z.
        rule = rr.parse(
            "RRULE:FREQ=WEEKLY\nRDATE:20260501T090000",
            self.DTSTART,
            ZoneInfo("Europe/Paris"),
        )
        self.assertIn(datetime(2026, 5, 1, 7, tzinfo=UTC), self._instants(rule))

    def test_tzid_rdate_lands_at_the_zone_instant(self):
        # 09:00 America/New_York on 1 May is 13:00Z (EDT).
        rule = rr.parse(
            "RRULE:FREQ=WEEKLY\nRDATE;TZID=America/New_York:20260501T090000",
            self.DTSTART,
        )
        self.assertIn(datetime(2026, 5, 1, 13, tzinfo=UTC), self._instants(rule))

    def test_date_valued_rdate_lands_at_midnight(self):
        rule = rr.parse("RRULE:FREQ=WEEKLY\nRDATE;VALUE=DATE:20260601", self.DTSTART)
        self.assertIn(datetime(2026, 6, 1, 0, tzinfo=UTC), self._instants(rule, 60))

    def test_period_rdate_recurs_at_its_start(self):
        rule = rr.parse(
            "RRULE:FREQ=WEEKLY\nRDATE;VALUE=PERIOD:20260401T090000Z/PT1H",
            self.DTSTART,
        )
        self.assertIn(datetime(2026, 4, 1, 9, tzinfo=UTC), self._instants(rule))

    def test_unreadable_date_value_degrades_to_no_series(self):
        with self.assertLogs(
            "workspace.calendar.services.recurrence_rule", "WARNING"
        ) as logs:
            self.assertIsNone(
                rr.parse("RRULE:FREQ=WEEKLY\nRDATE:not-a-date", self.DTSTART)
            )
        self.assertIn("Unparseable recurrence rule", logs.output[0])


class DateOnlyUntilTests(SimpleTestCase):
    """dateutil rejects any UNTIL that is not a UTC instant under an aware
    dtstart, which is exactly the form RFC 5545 mandates for an all-day
    series. The rewrite happens on the parser's input only."""

    DTSTART = datetime(2026, 1, 6, 10, tzinfo=UTC)

    def test_date_only_until_parses(self):
        rule = rr.parse("RRULE:FREQ=DAILY;UNTIL=20260110", self.DTSTART)
        self.assertIsNotNone(rule)
        self.assertEqual(list(rule)[-1], datetime(2026, 1, 10, 10, tzinfo=UTC))

    def test_date_only_until_covers_the_whole_final_day(self):
        # An occurrence later in the day than midnight still belongs to the
        # series; a midnight reading would silently drop it.
        rule = rr.parse(
            "RRULE:FREQ=DAILY;BYHOUR=10,23;UNTIL=20260107",
            datetime(2026, 1, 7, 10, tzinfo=UTC),
        )
        self.assertEqual(len(list(rule)), 2)

    def test_naive_until_is_read_in_the_series_zone(self):
        rule = rr.parse(
            "RRULE:FREQ=DAILY;UNTIL=20260110T090000",
            datetime(2026, 1, 6, 8, tzinfo=UTC),
            ZoneInfo("Europe/Paris"),
        )
        last = list(rule)[-1].astimezone(UTC)
        self.assertEqual(last, datetime(2026, 1, 10, 8, tzinfo=UTC))

    def test_apply_rule_bounds_a_date_only_until_series(self):
        event = _StubEvent(
            start=datetime(2026, 1, 6, 10, tzinfo=UTC),
            end=datetime(2026, 1, 6, 11, tzinfo=UTC),
        )
        rr.apply_rule(event, "RRULE:FREQ=DAILY;UNTIL=20260110")
        self.assertTrue(event.is_recurring)
        self.assertEqual(event.recurrence_until, datetime(2026, 1, 10, 11, tzinfo=UTC))
        # The stored text keeps the client's bytes.
        self.assertEqual(event.recurrence_rule, "RRULE:FREQ=DAILY;UNTIL=20260110")


class LooseBoundTests(SimpleTestCase):
    """When exact iteration is abandoned the fallback bound must never sit
    before the series' true last occurrence - erring low prunes live events
    out of a window silently."""

    DTSTART = datetime(2026, 1, 6, 10, tzinfo=UTC)

    def test_rdate_later_than_every_until_is_part_of_the_bound(self):
        bound = rr.last_occurrence_end(
            f"{DENSE};UNTIL=20900201T000000Z\nRDATE:20990101T090000Z",
            self.DTSTART,
        )
        self.assertEqual(bound, datetime(2099, 1, 1, 9, tzinfo=UTC))

    def test_date_only_until_bound_reaches_the_end_of_that_day(self):
        bound = rr.last_occurrence_end(f"{DENSE};UNTIL=20900201", self.DTSTART)
        self.assertEqual(bound, datetime(2090, 2, 1, 23, 59, 59, tzinfo=UTC))

    def test_unreadable_rdate_makes_the_series_unbounded(self):
        # None never prunes, so it is the safe answer when the bound cannot
        # be established.
        self.assertIsNone(
            rr._loose_bound(
                "RRULE:FREQ=DAILY;UNTIL=20260201T000000Z\nRDATE:nonsense", None
            )
        )


class TruncateBeforePeriodTests(SimpleTestCase):
    def test_period_rdate_is_compared_on_its_start(self):
        result = rr.truncate_before(
            "RRULE:FREQ=DAILY\n"
            "RDATE;VALUE=PERIOD:20260401T090000Z/PT1H,20260501T090000Z/PT1H",
            datetime(2026, 3, 1, 9, tzinfo=UTC),
            datetime(2026, 4, 15, tzinfo=UTC),
        )
        self.assertIn("20260401T090000Z/PT1H", result)
        self.assertNotIn("20260501", result)

    def test_unreadable_value_is_kept_rather_than_deleted(self):
        result = rr.truncate_before(
            "RRULE:FREQ=DAILY\nRDATE:nonsense",
            datetime(2026, 3, 1, 9, tzinfo=UTC),
            datetime(2026, 4, 15, tzinfo=UTC),
        )
        self.assertIn("RDATE:nonsense", result)


class UnparseableRuleWriteTests(SimpleTestCase):
    """Text nothing can parse is not a series.

    Marking it one leaves a master with recurrence_until=None, which no window
    query can prune: it is loaded, expanded and logged on every calendar read
    of every window, for every user who can see it.
    """

    def test_apply_rule_refuses_to_call_garbage_a_series(self):
        event = _StubEvent(start=datetime(2026, 1, 6, 10, tzinfo=UTC))
        with self.assertLogs("workspace.calendar.services.recurrence_rule", "WARNING"):
            rr.apply_rule(event, "total garbage")
        self.assertEqual(event.recurrence_rule, "total garbage")
        self.assertFalse(event.is_recurring)
        self.assertIsNone(event.recurrence_until)


class NonPositiveIntervalTests(SimpleTestCase):
    """RFC 5545 3.3.10 requires INTERVAL to be a positive integer.

    dateutil accepts zero and negatives, and the anchoring optimization
    divides the pre-window gap by the interval, so an INTERVAL=0 rule raised
    ZeroDivisionError out of the expansion instead of degrading.
    """

    DTSTART = datetime(2020, 1, 1, 9, tzinfo=UTC)

    def test_zero_interval_is_not_a_series(self):
        self.assertIsNone(rr.parse("RRULE:FREQ=DAILY;INTERVAL=0", self.DTSTART))

    def test_negative_interval_is_not_a_series(self):
        self.assertIsNone(rr.parse("RRULE:FREQ=DAILY;INTERVAL=-2", self.DTSTART))

    def test_non_numeric_interval_is_not_a_series(self):
        self.assertIsNone(rr.parse("RRULE:FREQ=DAILY;INTERVAL=x", self.DTSTART))

    def test_positive_interval_still_parses(self):
        self.assertIsNotNone(rr.parse("RRULE:FREQ=DAILY;INTERVAL=2", self.DTSTART))


class ContinueAfterTests(SimpleTestCase):
    """The continuation half of a "this and all following" split.

    Only COUNT needs rewriting: it would otherwise restart its tally at the
    split point, so a COUNT=10 series split after three occurrences would run
    to 13 in total.
    """

    DTSTART = datetime(2026, 1, 1, 9, tzinfo=UTC)

    def _cut(self, rule, index):
        return list(rr.parse(rule, self.DTSTART))[index]

    def test_count_is_reduced_to_what_is_left(self):
        rule = "RRULE:FREQ=DAILY;COUNT=10"
        cut = self._cut(rule, 3)
        self.assertEqual(
            rr.continue_after(rule, self.DTSTART, cut),
            "RRULE:FREQ=DAILY;COUNT=7",
        )

    def test_split_halves_sum_to_the_original_length(self):
        rule = "RRULE:FREQ=DAILY;COUNT=10"
        cut = self._cut(rule, 3)
        kept = list(rr.parse(rr.truncate_before(rule, self.DTSTART, cut), self.DTSTART))
        rest = list(rr.parse(rr.continue_after(rule, self.DTSTART, cut), cut))
        self.assertEqual(len(kept) + len(rest), 10)

    def test_each_counted_rule_is_recounted_on_its_own(self):
        """The rule beside them may well recur forever."""
        rule = "RRULE:FREQ=DAILY;COUNT=3\nRRULE:FREQ=WEEKLY\nRRULE:FREQ=MONTHLY;COUNT=5"
        self.assertEqual(
            rr.continue_after(rule, self.DTSTART, self.DTSTART + timedelta(days=1)),
            "RRULE:FREQ=DAILY;COUNT=2\nRRULE:FREQ=WEEKLY\nRRULE:FREQ=MONTHLY;COUNT=4",
        )
        self.assertEqual(
            rr.continue_after(rule, self.DTSTART, self.DTSTART + timedelta(days=7)),
            "RRULE:FREQ=WEEKLY\nRRULE:FREQ=MONTHLY;COUNT=4",
        )

    def test_excluded_and_extra_dates_do_not_enter_the_count(self):
        rule = (
            "RRULE:FREQ=DAILY;COUNT=10\n"
            "EXDATE:20260102T090000Z,20260107T090000Z\n"
            "RDATE:20260103T150000Z,20260120T150000Z"
        )
        whole = list(rr.parse(rule, self.DTSTART))
        cut = datetime(2026, 1, 5, 9, tzinfo=UTC)

        rest = rr.continue_after(rule, self.DTSTART, cut)

        self.assertEqual(
            rest,
            "RRULE:FREQ=DAILY;COUNT=6\nEXDATE:20260107T090000Z\nRDATE:20260120T150000Z",
        )
        kept = rr.truncate_before(rule, self.DTSTART, cut)
        self.assertEqual(
            [*rr.parse(kept, self.DTSTART), *rr.parse(rest, cut)],
            whole,
        )

    def test_a_rule_over_by_the_split_is_left_out(self):
        cut = datetime(2026, 1, 10, 9, tzinfo=UTC)
        for bound in ("COUNT=3", "UNTIL=20260103T090000Z"):
            with self.subTest(bound=bound):
                rule = f"RRULE:FREQ=DAILY;{bound}\nRDATE:20260110T090000Z"
                self.assertEqual(
                    rr.continue_after(rule, self.DTSTART, cut),
                    "RDATE:20260110T090000Z",
                )

    def test_a_rule_without_its_property_name_is_recounted(self):
        self.assertEqual(
            rr.continue_after(
                "FREQ=DAILY;COUNT=10", self.DTSTART, self.DTSTART + timedelta(days=3)
            ),
            "RRULE:FREQ=DAILY;COUNT=7",
        )

    def test_until_rules_are_left_alone(self):
        rule = "RRULE:FREQ=DAILY;UNTIL=20260110T090000Z"
        cut = self._cut(rule, 3)
        self.assertEqual(rr.continue_after(rule, self.DTSTART, cut), rule)

    def test_unbounded_rules_are_left_alone(self):
        rule = "RRULE:FREQ=WEEKLY"
        self.assertEqual(
            rr.continue_after(rule, self.DTSTART, self.DTSTART + timedelta(days=21)),
            rule,
        )


class MoveRuleTests(SimpleTestCase):
    """The dates a rule names move with its series."""

    def _move(self, rule, start, moved, zone=UTC, *, all_day=(False, False), here=None):
        was, now = all_day
        before = (start.astimezone(UTC), was, here or zone)
        after = (moved.astimezone(UTC), now, zone)
        return rr.move_rule(rule, rr.SeriesMove(before, after, rule, rule), zone)

    def test_dates_move_on_the_clock_of_the_series(self):
        paris = ZoneInfo("Europe/Paris")
        start = datetime(2026, 3, 16, 9, tzinfo=paris)
        # One on each side of the clock change of 29 March.
        rule = (
            "RRULE:FREQ=WEEKLY\n"
            "EXDATE;TZID=Europe/Paris:20260323T090000,20260330T090000\n"
            "RDATE:20260401T090000"
        )
        self.assertEqual(
            self._move(rule, start, start.replace(hour=10), paris),
            "RRULE:FREQ=WEEKLY\n"
            "EXDATE:20260323T090000Z,20260330T080000Z\n"
            "RDATE:20260401T080000Z",
        )

    def test_a_slot_in_the_hour_a_clock_change_skips(self):
        paris = ZoneInfo("Europe/Paris")
        start = datetime(2026, 3, 28, 2, 30, tzinfo=paris)
        # 02:30 does not exist on 29 March: that occurrence is at 03:30.
        self.assertEqual(
            self._move(
                "RRULE:FREQ=DAILY\nEXDATE:20260329T013000Z",
                start,
                start.replace(hour=9),
                paris,
            ),
            "RRULE:FREQ=DAILY\nEXDATE:20260329T073000Z",
        )

    def test_a_time_the_rule_names_stays(self):
        start = datetime(2026, 1, 1, 9, tzinfo=UTC)
        rule = (
            "RRULE:FREQ=DAILY;UNTIL=20260110T150000Z;BYHOUR=9,15\n"
            "EXDATE:20260104T150000Z"
        )
        for moved, expected in (
            # The hour comes from the rule, the minutes from the start.
            (start.replace(hour=10), rule),
            (start.replace(hour=10, minute=30), rule.replace("T150000Z", "T153000Z")),
        ):
            with self.subTest(moved=moved):
                self.assertEqual(self._move(rule, start, moved), expected)

    def test_each_rule_moves_its_own_slots(self):
        start = datetime(2026, 1, 5, 9, tzinfo=UTC)
        self.assertEqual(
            self._move(
                "RRULE:FREQ=DAILY;BYHOUR=15;COUNT=15\n"
                "RRULE:FREQ=WEEKLY;COUNT=3\n"
                "EXDATE:20260106T150000Z,20260112T090000Z",
                start,
                start.replace(hour=10),
            ),
            "RRULE:FREQ=DAILY;BYHOUR=15;COUNT=15\n"
            "RRULE:FREQ=WEEKLY;COUNT=3\n"
            "EXDATE:20260106T150000Z,20260112T100000Z",
        )

    def test_an_end_follows_the_days_the_series_turned_all_day_falls_on(self):
        # 20:00 in Los Angeles is the next day in Paris, where it was edited.
        los_angeles = ZoneInfo("America/Los_Angeles")
        for until in (
            # The last occurrence itself, and the end of its day in Paris.
            "20260110T040000Z",
            "20260110T225959Z",
        ):
            with self.subTest(until=until):
                self.assertEqual(
                    self._move(
                        f"RRULE:FREQ=DAILY;UNTIL={until}",
                        datetime(2026, 1, 1, 20, tzinfo=los_angeles),
                        datetime(2026, 1, 2, tzinfo=UTC),
                        UTC,
                        all_day=(False, True),
                        here=los_angeles,
                    ),
                    "RRULE:FREQ=DAILY;UNTIL=20260110",
                )

    def test_a_period_keeps_its_length(self):
        start = datetime(2026, 1, 1, 9, tzinfo=UTC)
        self.assertEqual(
            self._move(
                "RDATE;VALUE=PERIOD:20260110T090000Z/PT1H,"
                "20260111T090000Z/20260111T110000Z",
                start,
                start.replace(hour=10),
            ),
            "RDATE;VALUE=PERIOD:20260110T100000Z/20260110T110000Z,"
            "20260111T100000Z/20260111T120000Z",
        )

    def test_dates_of_a_series_turned_all_day_become_days(self):
        tokyo = ZoneInfo("Asia/Tokyo")
        self.assertEqual(
            self._move(
                "RRULE:FREQ=DAILY;UNTIL=20260109T230000Z\nEXDATE:20260104T230000Z",
                datetime(2026, 1, 1, 8, tzinfo=tokyo),
                datetime(2026, 1, 1, tzinfo=UTC),
                UTC,
                all_day=(False, True),
                here=tokyo,
            ),
            "RRULE:FREQ=DAILY;UNTIL=20260110\nEXDATE;VALUE=DATE:20260105",
        )

    def test_an_end_naming_the_last_occurrence_keeps_it(self):
        start = datetime(2026, 1, 1, 9, tzinfo=UTC)
        for until, moved in (
            ("20260110T090000Z", "20260110T110000Z"),
            # The end of a day, as the picker writes it.
            ("20260110T235959Z", "20260110T235959Z"),
        ):
            with self.subTest(until=until):
                self.assertEqual(
                    self._move(
                        f"RRULE:FREQ=DAILY;UNTIL={until}", start, start.replace(hour=11)
                    ),
                    f"RRULE:FREQ=DAILY;UNTIL={moved}",
                )
