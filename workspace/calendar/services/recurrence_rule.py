"""Parse, derive from, describe and rewrite RFC 5545 recurrence rules.

``Event.recurrence_rule`` holds the client's recurrence lines verbatim. It is
the only faithful representation and the one calendar clients compare against,
so nothing in this module ever normalizes it on the way in.

``Event.is_recurring`` and ``Event.recurrence_until`` are derived from that text
purely so the calendar's two hot queries stay indexable. ``apply_rule`` is their
only writer; ``tests/test_recurrence_invariant.py`` fails the build on any
assignment to them elsewhere.

``icalendar`` is the only thing here that understands RFC 5545 syntax, reading
and writing alike: ``Contentline`` splits a property into its name, parameters
and value, ``vRecur`` reads an RRULE body into already-typed parts and writes
one back, ``vDDDLists`` reads an RDATE's values. Re-serializing an RRULE
reorders its parts (``FREQ;BYDAY;COUNT`` comes back as ``FREQ;COUNT;BYDAY`` -
identical meaning, different bytes), so a rule an operation does not have to
change is returned untouched rather than round-tripped: ``continue_after``,
``truncate_before`` and ``move_rule`` leave every line but the ones they have to
rewrite alone. ``_normalize_for_parse`` is the one place
that reorders freely - its output goes straight to dateutil and is discarded.
"""

import logging
from datetime import UTC, datetime, time, timedelta
from itertools import islice
from math import prod
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import regex
from dateutil.rrule import rrulestr
from django.utils import timezone
from django.utils.dates import WEEKDAYS, WEEKDAYS_ABBR
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext_lazy
from icalendar.parser import Contentline
from icalendar.prop import vDDDLists, vRecur

from workspace.common.logging import scrub

from .timezones import zone_from_tzid

logger = logging.getLogger(__name__)

# Occurrences to walk before abandoning an exact last-occurrence search. A
# daily series fires ~365 times a year, so this clears any real calendar while
# bounding a dense hostile one to a few milliseconds.
MAX_ITERATIONS = 10_000

# Occurrences come in the order of the wall clock, which a clock change can
# make go back in time: one this far past an instant settles it.
CLOCK_SLACK = timedelta(days=2)

# How far past its start a series is walked. Occurrences decades apart, or all
# excluded, take seconds to walk to the year 9999 and never reach
# MAX_ITERATIONS.
MAX_YEARS = 1000

# What parse() takes on. dateutil walks a rule until something matches, up to
# the year 9999: a second or two for one that nothing does, by the day, and
# hours by the minute. Calendars offer no frequency under the day.
MAX_RULES = 5
MAX_RULE_TEXT = 64 * 1024
MAX_TIMES_A_DAY = 24
MAX_VALUES = 100
MAX_POSITIONS = 10
_SUB_DAILY = {"HOURLY", "MINUTELY", "SECONDLY"}
_TIMES_OF_DAY = ("BYHOUR", "BYMINUTE", "BYSECOND")
_DAY_PARTS = {"BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO"}
_RECUR_PARTS = {
    "FREQ",
    "INTERVAL",
    "COUNT",
    "UNTIL",
    "WKST",
    "BYMONTH",
    "BYSETPOS",
    *_DAY_PARTS,
    *_TIMES_OF_DAY,
}

_SIMPLE_FREQ = {
    "DAILY": "daily",
    "WEEKLY": "weekly",
    "MONTHLY": "monthly",
    "YEARLY": "yearly",
}
_SIMPLE_FREQ_INVERSE = {value: key for key, value in _SIMPLE_FREQ.items()}

# Steps the dtstart re-anchoring optimization can compute algebraically.
_FIXED_STEP_FREQ = {"DAILY", "WEEKLY"}

_INTERVAL_RE = regex.compile(r"(?:^|;)\s*INTERVAL\s*=([^;]*)", regex.IGNORECASE)

# describe()'s summary for each picker frequency: (interval of 1, interval
# of N). Whole sentences rather than "Every" + unit, because the French
# article agrees with the unit ("tous les jours", "toutes les semaines").
_FREQUENCY_SUMMARIES = {
    "daily": (gettext_lazy("Every day"), gettext_lazy("Every %(count)s days")),
    "weekly": (gettext_lazy("Every week"), gettext_lazy("Every %(count)s weeks")),
    "monthly": (gettext_lazy("Every month"), gettext_lazy("Every %(count)s months")),
    "yearly": (gettext_lazy("Every year"), gettext_lazy("Every %(count)s years")),
}

# describe()'s BY-qualified branch: rules to_simple() rejects (a BYDAY, a
# BYMONTHDAY, a COUNT) but that still phrases into a short English sentence.
# Anything wider than this set - BYSETPOS, BYMONTH, BYWEEKNO, a second RRULE
# line, an RDATE - keeps returning the raw rule text, same as before.
_BY_QUALIFIED_KEYS = {"FREQ", "INTERVAL", "BYDAY", "BYMONTHDAY", "COUNT", "UNTIL"}

# BYDAY codes to the index of Django's translated WEEKDAYS / WEEKDAYS_ABBR.
_WEEKDAY_INDEX = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}

_ORDINAL_LABELS = {
    1: pgettext_lazy("nth weekday of the month", "1st"),
    2: pgettext_lazy("nth weekday of the month", "2nd"),
    3: pgettext_lazy("nth weekday of the month", "3rd"),
    4: pgettext_lazy("nth weekday of the month", "4th"),
    -1: pgettext_lazy("nth weekday of the month", "last"),
}


def _ical_utc(value):
    """Format an aware datetime as an RFC 5545 UTC DATE-TIME."""
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def stored_lines(text):
    """The content lines of a stored *text*, without the blank ones.

    Not ``splitlines()``, which also breaks a line at characters that are part
    of its text in iCalendar: a vertical tab, U+2028...
    """
    lines = (text or "").replace("\r", "\n").split("\n")
    return [line for line in lines if line.strip()]


def _rule_lines(rule_text):
    """The recurrence lines, each a complete property.

    A line that names no property is an RRULE, as dateutil reads it.
    """
    lines = map(str.strip, stored_lines(rule_text))
    return [line if ":" in line else f"RRULE:{line}" for line in lines]


def same_rule(rule_text, other):
    """Whether two texts hold the same recurrence lines."""
    return _rule_lines(rule_text) == _rule_lines(other)


def contentline(line):
    """Split one content line into ``(NAME, parameters, value)``.

    ``RDATE;TZID=America/New_York:20260501T090000`` ->
    ``("RDATE", {"TZID": "America/New_York"}, "20260501T090000")``. None when
    icalendar cannot read the line at all, which every caller treats as "not a
    property I handle": text that malformed is reported once, by ``parse``.
    """
    try:
        name, params, value = Contentline(line).parts()
    except ValueError:
        return None
    return name.upper(), params, value


def _recur_parts(value):
    """Read an RRULE body into ``{"FREQ": ["DAILY"], "COUNT": [5]}``, or None.

    Every part is a list of already-typed values: COUNT and INTERVAL are ints,
    UNTIL is a date or a datetime, a BYDAY entry carries ``.relative`` and
    ``.weekday``. None means icalendar refused the body, which every reader
    treats like a shape it does not recognise.
    """
    try:
        return dict(vRecur.from_ical(value))
    except ValueError, TypeError:
        return None


def _rrule_parts(line):
    """``_recur_parts`` for a line that is exactly an unparameterized RRULE.

    None for anything else - another property, an RRULE carrying a parameter,
    an unreadable line, a body icalendar refuses - which is the answer the
    strict readers want for all four.
    """
    parsed = contentline(line)
    if parsed is None:
        return None
    name, params, value = parsed
    if name != "RRULE" or params:
        return None
    return _recur_parts(value)


def _rrule_bodies(rule_text):
    """The value of every RRULE line in *rule_text*, in order."""
    bodies = []
    for line in _rule_lines(rule_text):
        parsed = contentline(line)
        if parsed is not None and parsed[0] == "RRULE":
            bodies.append(parsed[2])
    return bodies


def _recur_body(parts):
    """An RRULE body written back from its ``_recur_parts``."""
    return vRecur(parts).to_ical().decode()


def _single(parts, key, default=None):
    """First value of a vRecur part, or *default* when the part is absent."""
    values = parts.get(key)
    return values[0] if values else default


def _zone_or_utc(tzid):
    """Resolve a TZID parameter to a zone, or UTC when missing/unrecognised."""
    return zone_from_tzid(tzid) or UTC


def _zone_from_name(name):
    """Resolve an IANA zone name to a ZoneInfo, or None for the legacy UTC path.

    ``timezones.event_timezone``'s contract, for a bare name.
    """
    if not name or name == "UTC":
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return None


def _until_instant(value, zone):
    """UTC instant for an ``UNTIL`` value in any RFC 5545 form.

    icalendar hands back an aware datetime for the ``Z`` form (already an
    instant), a naive one for a local DATE-TIME (a wall-clock time in *zone*)
    and a date for the DATE form. A bare DATE covers the whole day (RFC 5545
    3.3.10 requires that form when DTSTART is a DATE, which is what every
    client emits for a bounded all-day series), so it resolves to the last
    second of that day - the inclusive reading, and the only one that cannot
    place the bound before the series' true final occurrence.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=zone)
        return value.astimezone(UTC)
    return datetime.combine(value, time(23, 59, 59), tzinfo=zone).astimezone(UTC)


def _until_label(value):
    """An ``UNTIL`` value as the picker and the summary show it.

    A bare DATE (the form a bounded all-day series uses) and a floating
    DATE-TIME (no zone, the series' own wall clock) name a calendar day,
    which no reader's timezone may shift: the first stays a ``date``, the
    second keeps its naive wall-clock time. A UTC DATE-TIME becomes an
    aware UTC datetime, an instant each reader localizes.

    Deliberately not ``_until_instant``, which stretches a DATE to the last
    second of its day because it is computing a bound.
    """
    if isinstance(value, datetime) and value.tzinfo:
        return value.astimezone(UTC)
    return value


def _value_instant(value, zone):
    """Aware instant for one date value icalendar has already typed."""
    if isinstance(value, tuple):
        # A PERIOD ("<start>/<end>" or "<start>/<duration>") recurs at its
        # start; the length is the occurrence's, not the series'.
        value = value[0]
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone)
    return datetime.combine(value, time(), tzinfo=zone)


def _date_list_instants(value, params, zone):
    """Aware instants for one RDATE/EXDATE property value.

    Covers every value form clients emit: a UTC DATE-TIME, a wall-clock
    DATE-TIME under a TZID parameter (or floating, resolved in *zone*), a bare
    DATE under ``VALUE=DATE``, and a PERIOD. Raises ValueError on a value
    icalendar cannot read.
    """
    text = value.strip().strip(",")
    if not text:
        return []
    value_zone = _zone_or_utc(params["TZID"]) if "TZID" in params else zone
    return [_value_instant(parsed, value_zone) for parsed in vDDDLists.from_ical(text)]


def _utc_values(body, slots):
    """The value of an RDATE or EXDATE whose dates are now *slots*, in UTC.

    *body* is the value they come from: a PERIOD keeps its length.
    """
    values = vDDDLists.from_ical(body.strip().strip(","))
    written = []
    for slot, value in zip(slots, values, strict=True):
        text = _ical_utc(slot)
        if isinstance(value, tuple):
            start, end = value
            if isinstance(end, timedelta):
                # Days are the calendar's, hours are elapsed time, whatever
                # the clock does meanwhile (RFC 5545 3.3.6).
                finish = (slot + timedelta(days=end.days)).astimezone(UTC)
                finish += timedelta(seconds=end.seconds)
            else:
                finish = slot + (end - start)
            text += f"/{_ical_utc(finish)}"
        written.append(text)
    return ",".join(written)


def without_zone(line, zone):
    """*line*, a date property in *zone*, with its dates as UTC instants.

    For a zone its TZID alone does not name: nothing reading the stored line
    later could resolve it. A line of bare days, which no zone moves, is left
    as it is.
    """
    name, params, body = contentline(line)
    values = vDDDLists.from_ical(body.strip().strip(","))
    if not all(isinstance(value, datetime | tuple) for value in values):
        return line
    slots = [_value_instant(value, zone) for value in values]
    del params["TZID"]
    head = ";".join(filter(None, [name, params.to_ical().decode()]))
    return f"{head}:{_utc_values(body, slots)}"


def _normalized_rrule_body(value, zone):
    """An RRULE body as icalendar reads it, its UNTIL a UTC DATE-TIME.

    dateutil refuses any UNTIL that is not a UTC instant once dtstart is
    aware, which would reject the bounded all-day rules Google and Thunderbird
    emit. The result is handed to ``rrulestr`` and thrown away, so the part
    reordering re-serializing costs never reaches the stored column. Every
    body is written back, changed or not: dateutil splits a text its own way,
    and must walk the rule ``_refusal`` has read, not another one.
    """
    parts = _recur_parts(value)
    until = _single(parts, "UNTIL")
    if until is not None:
        parts["UNTIL"] = [_until_instant(until, zone)]
    return _recur_body(parts)


def _normalize_for_parse(rule_text, zone):
    """*rule_text* in the narrow dialect dateutil accepts, and what it excludes.

    dateutil's ``rrulestr`` rejects every RDATE property parameter but
    ``VALUE=DATE-TIME``, and parses the remaining values with no timezone at
    all, so a floating RDATE comes back naive and blows up on the first
    comparison with an aware RRULE stream. Resolving every date value to a UTC
    instant here keeps the stored text verbatim while handing the engine
    something it can iterate.

    Raises ValueError on a value it cannot read, which ``parse`` turns into
    "not a series" plus a scrubbed log line - a rule silently missing half its
    dates would be worse than one that visibly does not recur.
    """
    out, excluded = [], set()
    for line in _rule_lines(rule_text):
        parsed = contentline(line)
        if parsed is None:
            raise ValueError("a line is not a property")
        prop, params, value = parsed
        if prop == "RRULE":
            out.append(f"{prop}:{_normalized_rrule_body(value, zone)}")
        elif prop == "EXDATE":
            excluded.update(
                dt.astimezone(UTC) for dt in _date_list_instants(value, params, zone)
            )
        elif prop == "RDATE":
            instants = _date_list_instants(value, params, zone)
            if instants:
                out.append(f"{prop}:" + ",".join(_ical_utc(dt) for dt in instants))
        else:
            raise ValueError("a property is not one of a recurrence")
    return "\n".join(out), excluded


def _has_non_positive_interval(rule_text):
    """True when any RRULE carries an INTERVAL that is not a positive integer.

    RFC 5545 3.3.10 requires INTERVAL to be a positive integer, but dateutil
    accepts zero and negatives. Zero is the dangerous one: the anchoring
    optimization multiplies the frequency's step by the interval and divides
    the pre-window gap by it, so INTERVAL=0 raises ZeroDivisionError out of
    the expansion rather than degrading. Rejecting it here, where every read
    already passes, keeps that failure a non-series instead of a 500.

    Reads the literal rather than icalendar's typed value on purpose:
    ``vRecur.from_ical`` refuses a body as a whole, so ``INTERVAL=x`` would
    come back as "this rule is malformed" with no way to tell it from a broken
    FREQ - and those two deserve different warnings.
    """
    for body in _rrule_bodies(rule_text):
        for raw in _INTERVAL_RE.findall(body):
            try:
                if int(raw) < 1:
                    return True
            except ValueError:
                return True
    return False


def _refusal(rule_text):
    """Why *rule_text* is not worth handing to dateutil, or None."""
    if len(rule_text) > MAX_RULE_TEXT:
        return "it is too long"
    if _has_non_positive_interval(rule_text):
        return "INTERVAL must be a positive integer"
    bodies = _rrule_bodies(rule_text)
    if len(bodies) > MAX_RULES:
        return "it holds too many rules"
    return next(filter(None, map(_density_refusal, bodies)), None)


def _density_refusal(body):
    """Why one RRULE body fires too often, or takes too long to walk."""
    parts = _recur_parts(body)
    if parts is None or "FREQ" not in parts or set(parts) - _RECUR_PARTS:
        return "it is malformed"
    freq = _single(parts, "FREQ")
    if freq in _SUB_DAILY:
        return "it recurs more often than every day"
    times = prod(len(parts.get(part, [None])) for part in _TIMES_OF_DAY)
    if times > MAX_TIMES_A_DAY:
        return "it names too many times of day"
    if (
        sum(map(len, parts.values())) > MAX_VALUES
        or len(parts.get("BYSETPOS", ())) > MAX_POSITIONS
    ):
        return "it names too many days"
    if freq == "DAILY" and "BYSETPOS" in parts:
        return "it names positions among the times of one day"
    return None


def _ever_matches(body, anchor):
    """Whether an RRULE names days that exist, whatever its bound leaves of them.

    One that does not is walked to the year 9999 each time it is read.
    """
    parts = _recur_parts(body)
    for bound in ("COUNT", "UNTIL"):
        parts.pop(bound, None)
    rule = rrulestr(_recur_body(parts), dtstart=anchor)
    return next(iter(rule), None) is not None


class _Series:
    """The occurrences of a rule, walked for MAX_YEARS past its start.

    Raises ValueError beyond: what every reader takes for a rule it cannot
    walk to its end. The excluded ones are left out here and not by dateutil,
    which goes through all of them without giving a chance to stop.
    """

    def __init__(self, rules, excluded, start):
        self._rules = rules
        self._excluded = excluded
        self._last_year = start.year + MAX_YEARS

    def __iter__(self):
        for occurrence in self._rules:
            if occurrence.year > self._last_year:
                raise ValueError("it takes too long to walk")
            if occurrence.astimezone(UTC) not in self._excluded:
                yield occurrence


def parse(rule_text, dtstart, tz=None):
    """The occurrences of *rule_text* anchored at *dtstart*, to iterate.

    Returns None for a blank or unparseable rule. Callers treat None as "not a
    series": a malformed rule stored years ago must never 500 a calendar view.

    ``rrulestr`` builds an rruleset without checking that its parts are
    comparable, so a set that raises does so on the first iteration - far from
    here, inside whatever view happened to expand it. One occurrence is pulled
    under the guard to move that failure back to where it can still degrade.
    """
    if not rule_text:
        return None
    refusal = _refusal(rule_text)
    if refusal:
        logger.warning(
            "Unparseable recurrence rule %s: %s", scrub(rule_text[:200]), refusal
        )
        return None
    anchor = dtstart.astimezone(tz) if tz else dtstart
    zone = anchor.tzinfo or UTC
    try:
        if not all(_ever_matches(body, anchor) for body in _rrule_bodies(rule_text)):
            raise ValueError("a rule of it matches no day")
        text, excluded = _normalize_for_parse(rule_text, zone)
        rules = rrulestr(text, dtstart=anchor, forceset=True)
        rule = _Series(rules, excluded, anchor)
        next(iter(rule), None)
    except (ValueError, TypeError, LookupError, OverflowError) as exc:
        logger.warning(
            "Unparseable recurrence rule %s: %s", scrub(rule_text), scrub(str(exc))
        )
        return None
    return rule


def known_absent(rule, slots):
    """Those of *slots* (aware UTC) that *rule*, a parsed one, is known not to
    have. One past where the walk had to stop is not among them: it may exist.
    """
    awaited = set(slots)
    if not awaited:
        return awaited
    end = max(awaited) + CLOCK_SLACK
    reached = None
    try:
        for walked, occurrence in enumerate(rule):
            if walked >= 2 * MAX_ITERATIONS:
                break
            reached = occurrence.astimezone(UTC)
            awaited.discard(reached)
            if not awaited or reached > end:
                return awaited
        else:
            return awaited
    except TypeError, ValueError, LookupError, OverflowError:
        # Unwalkable from there on: only what comes before is settled.
        pass
    if reached is None:
        return set()
    return {slot for slot in awaited if slot < reached - CLOCK_SLACK}


def _is_bounded(rule_text):
    """True when every RRULE line carries an UNTIL or a COUNT.

    One unbounded RRULE makes the whole set infinite however bounded its
    siblings are, so this is an ``all`` and not an ``any``.
    """
    bodies = _rrule_bodies(rule_text)
    if not bodies:
        # RDATE-only sets are finite by construction.
        return True
    for body in bodies:
        parts = _recur_parts(body)
        # A body icalendar refuses is not a series at all, and ``parse`` says
        # so a line later; reporting it unbounded reaches that answer without
        # inventing a bound of its own.
        if parts is None or not ("UNTIL" in parts or "COUNT" in parts):
            return False
    return True


def _rdate_instants(rule_text, zone):
    """Every RDATE instant in *rule_text*, or None if any of them is unreadable.

    An RDATE sits outside the RRULE stream, so it is free to fall after every
    UNTIL in the text - which makes it part of the bound rather than noise.
    """
    instants = []
    for line in _rule_lines(rule_text):
        parsed = contentline(line)
        if parsed is None or parsed[0] != "RDATE":
            continue
        try:
            instants.extend(_date_list_instants(parsed[2], parsed[1], zone))
        except ValueError:
            return None
    return instants


def _loose_bound(rule_text, duration, zone=UTC):
    """Loosest safe bound when exact iteration was abandoned.

    Only safe when every RRULE line carries a literal UNTIL: a COUNT-only
    line's true last occurrence can fall well past the other lines' UNTIL
    values, and that can't be known without walking it - which is exactly
    what this function exists to avoid. So a mix of UNTIL and COUNT-only
    lines is reported as infinite (unbounded), not the max of the UNTIL
    literals present. That costs prune tightness, never correctness: it can
    only make the bound looser than the truth, never tighter.

    RDATEs are folded in the same way: one later than every UNTIL is the true
    last occurrence, and a bound that ignored it would sit *before* the end of
    the series - the one direction that silently deletes live events from a
    calendar view.
    """
    candidates = []
    for body in _rrule_bodies(rule_text):
        parts = _recur_parts(body)
        if parts is None or "UNTIL" not in parts:
            return None
        candidates.extend(_until_instant(value, zone) for value in parts["UNTIL"])
    rdates = _rdate_instants(rule_text, zone)
    if rdates is None:
        return None
    candidates.extend(dt.astimezone(UTC) for dt in rdates)
    if not candidates:
        return None
    latest = max(candidates)
    return latest + duration if duration else latest


def last_occurrence_end(rule_text, dtstart, duration=None, tz=None):
    """End instant of the series' final occurrence, or None when infinite.

    Deliberately the END of the last occurrence, not its start: the value is an
    upper bound for "can this series still overlap a window starting at X?",
    and an occurrence beginning before X can still run into it.
    """
    if not rule_text or not _is_bounded(rule_text):
        return None
    rule = parse(rule_text, dtstart, tz)
    if rule is None:
        return None
    anchor = dtstart.astimezone(tz) if tz else dtstart
    zone = anchor.tzinfo or UTC
    last = None
    try:
        for index, occurrence in enumerate(rule):
            if index >= MAX_ITERATIONS:
                return _loose_bound(rule_text, duration, zone)
            last = occurrence
    except (ValueError, TypeError, LookupError, OverflowError) as exc:
        # No bound is the safe answer: recurrence_until=None never prunes.
        logger.warning(
            "Unwalkable recurrence rule %s: %s", scrub(rule_text), scrub(str(exc))
        )
        return None
    if last is None:
        return None
    # Added in UTC, as the expansion does: in the series' own zone, an
    # occurrence that spans a spring-forward would end an hour early.
    last = last.astimezone(UTC)
    return last + duration if duration else last


def to_simple(rule_text):
    """Picker-shaped view of *rule_text*, or None when it cannot be expressed.

    None is what puts the web UI into read-only mode, so this errs strict:
    anything beyond FREQ/INTERVAL/UNTIL - a BYDAY, a COUNT, an RDATE, a second
    RRULE - disqualifies the rule rather than being silently dropped the next
    time someone saves the event from the web modal.
    """
    if not rule_text:
        return None
    lines = _rule_lines(rule_text)
    if len(lines) != 1:
        return None
    parts = _rrule_parts(lines[0])
    if parts is None or set(parts) - {"FREQ", "INTERVAL", "UNTIL"}:
        return None
    frequency = _SIMPLE_FREQ.get(_single(parts, "FREQ", ""))
    if frequency is None:
        return None
    until = _single(parts, "UNTIL")
    return {
        "frequency": frequency,
        "interval": int(_single(parts, "INTERVAL", 1)),
        "until": _until_label(until) if until is not None else None,
    }


def to_simple_json(rule_text):
    """`to_simple`, shaped for a JSON response - or None, same as `to_simple`.

    Single definition for the picker payload shape (frequency/interval/until
    as an ISO string) shared by EventSerializer and the occurrence-dict
    builders in recurrence.py, so the two callers can't drift apart.
    """
    simple = to_simple(rule_text)
    if simple is None:
        return None
    return {
        "frequency": simple["frequency"],
        "interval": simple["interval"],
        "until": _until_json(simple["until"]),
    }


def _until_json(until):
    """The picker's ``until``: an ISO instant, or a bare day it shows as is."""
    if until is None:
        return None
    if isinstance(until, datetime) and until.tzinfo is None:
        return until.date().isoformat()
    return until.isoformat()


def _until_phrase(until):
    """ ", until 1 March 2026" for an ``_until_label`` value.

    A UTC DATE-TIME is read on the reader's local day (the active
    timezone): the picker writes "until 1 March" from New York as 04:59 UTC
    on 2 March, which a UTC reading would hand back to its author as
    2 March. A date or a floating DATE-TIME is already a day. Shared by the
    FREQ/INTERVAL/UNTIL branch and the BY-qualified branch so the two never
    drift into two different UNTIL phrasings.
    """
    if isinstance(until, datetime) and until.tzinfo:
        until = timezone.localtime(until)
    return _(", until %(date)s") % {"date": date_format(until, "j F Y")}


def _count_phrase(count):
    """ ", for 10 occurrences"."""
    return ngettext(
        ", for %(count)s occurrence", ", for %(count)s occurrences", count
    ) % {"count": count}


def _by_qualified_tail(parts):
    """The ", for N occurrences" / ", until ..." suffix, or "" for neither.

    RFC 5545 forbids COUNT and UNTIL on the same RRULE line, so a rule
    carrying both is malformed; None tells the caller to fall back to the
    raw text rather than silently picking one.
    """
    if "COUNT" in parts and "UNTIL" in parts:
        return None
    if "COUNT" in parts:
        return _count_phrase(_single(parts, "COUNT"))
    if "UNTIL" in parts:
        return _until_phrase(_until_label(_single(parts, "UNTIL")))
    return ""


def _describe_byday(freq, interval, weekdays):
    """Phrase a BYDAY clause, or None outside the two shapes this covers.

    A single ordinal weekday (``2TU``) reads as "Every 2nd Tuesday of the
    month" and only makes sense against FREQ=MONTHLY - dateutil accepts an
    ordinal BYDAY on a YEARLY rule too, but that needs a BYMONTH alongside it
    to mean anything ("the 2nd Tuesday of March"), which is outside what this
    phrases. A weekday set with no ordinals (``MO,WE,FR``) reads as "Every
    week on Mon, Wed and Fri" and only makes sense against FREQ=WEEKLY.
    """
    tokens = [(day.relative, day.weekday) for day in weekdays]
    if not tokens:
        return None

    if len(tokens) == 1 and tokens[0][0] is not None:
        if freq != "MONTHLY":
            return None
        ordinal, weekday = tokens[0]
        label = _ORDINAL_LABELS.get(ordinal)
        if label is None:
            return None
        values = {
            "ordinal": label,
            "weekday": WEEKDAYS[_WEEKDAY_INDEX[weekday]],
            "count": interval,
        }
        if interval == 1:
            return _("Every %(ordinal)s %(weekday)s of the month") % values
        return (
            _("Every %(ordinal)s %(weekday)s of the month every %(count)s months")
            % values
        )

    if any(ordinal is not None for ordinal, _weekday in tokens):
        # A mixed or multi-entry ordinal set ("1MO,3MO") isn't one this
        # phrases; the raw text beats a confident mistranslation.
        return None
    if freq != "WEEKLY":
        return None

    labels = [
        str(WEEKDAYS_ABBR[_WEEKDAY_INDEX[weekday]]) for _ordinal, weekday in tokens
    ]
    if len(labels) == 1:
        days = labels[0]
    else:
        days = _("%(items)s and %(last)s") % {
            "items": ", ".join(labels[:-1]),
            "last": labels[-1],
        }
    if interval == 1:
        return _("Every week on %(days)s") % {"days": days}
    return _("Every %(count)s weeks on %(days)s") % {"count": interval, "days": days}


def _describe_bymonthday(freq, interval, days):
    """Phrase a single-day BYMONTHDAY clause, or None otherwise.

    Only a lone day number is covered ("Monthly on day 15", -1 as "on the
    last day") - a list of days ("15,20") is outside what this phrases.
    """
    if freq != "MONTHLY" or len(days) != 1:
        return None
    day = days[0]
    if day == -1:
        if interval == 1:
            return _("Monthly on the last day")
        return _("Every %(count)s months on the last day") % {"count": interval}
    if not 1 <= day <= 31:
        return None
    if interval == 1:
        return _("Monthly on day %(day)s") % {"day": day}
    return _("Every %(count)s months on day %(day)s") % {"count": interval, "day": day}


def _describe_by_qualified(rule_text):
    """describe()'s second attempt: rules to_simple() rejects that still
    phrase into English - an ordinal or weekday-set BYDAY, or a single-day
    BYMONTHDAY, each optionally closed with a COUNT or UNTIL tail.

    Returns None for anything wider (BYSETPOS, BYMONTH, a second RRULE line,
    an RDATE, ...), which tells describe() to fall back to the raw text.
    """
    lines = _rule_lines(rule_text)
    if len(lines) != 1:
        return None
    parts = _rrule_parts(lines[0])
    if parts is None or set(parts) - _BY_QUALIFIED_KEYS:
        return None
    if "BYDAY" in parts and "BYMONTHDAY" in parts:
        return None
    freq = _single(parts, "FREQ", "")
    interval = int(_single(parts, "INTERVAL", 1))

    if "BYDAY" in parts:
        body = _describe_byday(freq, interval, parts["BYDAY"])
    elif "BYMONTHDAY" in parts:
        body = _describe_bymonthday(freq, interval, parts["BYMONTHDAY"])
    else:
        return None
    if body is None:
        return None

    tail = _by_qualified_tail(parts)
    if tail is None:
        return None
    return body + tail


def describe(rule_text):
    """Human summary of *rule_text*, falling back to the raw text.

    Tries the picker's FREQ/INTERVAL/UNTIL shape first, then the wider set
    of BY-qualified shapes real clients emit most (an ordinal or weekday-set
    BYDAY, a single-day BYMONTHDAY, a COUNT or UNTIL tail on either).
    Anything past that is returned verbatim: the user sees a rule they
    cannot edit here rather than a confident mistranslation - and it stays
    unconnected to to_simple(), which must keep rejecting all of it so the
    picker never overwrites a rule it cannot represent.
    """
    simple = to_simple(rule_text)
    if simple is not None:
        one, many = _FREQUENCY_SUMMARIES[simple["frequency"]]
        interval = simple["interval"]
        summary = str(one) if interval == 1 else many % {"count": interval}
        if simple["until"]:
            summary += _until_phrase(simple["until"])
        return summary

    described = _describe_by_qualified(rule_text)
    return described if described is not None else rule_text


def _cut_line(body, anchor, instant):
    """How one RRULE stands at *instant*, whatever the other lines say.

    ``(how many of its candidates come before, the last of them, whether it
    has more)``. The candidates are the ones COUNT counts: what an EXDATE
    leaves out is one of them, what an RDATE adds is not. None when it takes
    too long to walk that far.
    """
    rules = rrulestr(_normalized_rrule_body(body, anchor.tzinfo), dtstart=anchor)
    before, last = 0, None
    try:
        for candidate in _Series(rules, (), anchor):
            if candidate >= instant:
                return before, last, True
            if before >= MAX_ITERATIONS:
                return None
            before, last = before + 1, candidate
    except ValueError, TypeError, LookupError, OverflowError:
        return None
    return before, last, False


def _with_dates(line, keep, zone):
    """An RDATE or EXDATE *line* with the values *keep* accepts, or None."""
    name, _sep, body = line.partition(":")
    _name, params, _value = contentline(line)
    values = body.split(",")
    kept = [
        value
        for value in values
        if all(map(keep, _date_list_instants(value, params, zone)))
    ]
    if len(kept) == len(values):
        return line
    return f"{name}:" + ",".join(kept) if any(kept) else None


def drop_dates_before(rule_text, instant, tz=None):
    """*rule_text* without the RDATE and EXDATE values before *instant*.

    They are the first half's once a series is split, whoever wrote the rule
    of the second one.
    """
    out = []
    for line in _rule_lines(rule_text):
        parsed = contentline(line)
        if parsed is not None and parsed[0] in ("RDATE", "EXDATE"):
            try:
                line = _with_dates(line, lambda date: date >= instant, tz or UTC)
            except ValueError:
                # Not a series: ``parse`` refuses the text as it stands.
                pass
        if line is not None:
            out.append(line)
    return "\n".join(out)


def continue_after(rule_text, dtstart, instant, tz=None):
    """Return *rule_text* rewritten for the second half of a series split.

    An UNTIL rule, or an unbounded one, re-anchored at the split point already
    yields exactly the remaining tail. A COUNT restarts its tally from the new
    anchor instead, so splitting COUNT=10 after three occurrences would leave
    3 + 10 rather than 10: each counted line is recounted on its own, and one
    that was over by then is left out.

    A line with nothing to rewrite comes back byte-identical, which keeps it
    out of the re-serializer that would reorder its parts for no gain.
    """
    if parse(rule_text, dtstart, tz) is None:
        return rule_text
    anchor = dtstart.astimezone(tz) if tz else dtstart
    out = []
    for line in _rule_lines(drop_dates_before(rule_text, instant, tz)):
        prop, _params, body = contentline(line)
        parts = _recur_parts(body) if prop == "RRULE" else {}
        if "UNTIL" in parts:
            until = _until_instant(_single(parts, "UNTIL"), anchor.tzinfo)
            if until < instant:
                continue
        elif "COUNT" in parts:
            cut = _cut_line(body, anchor, instant)
            if cut is not None:
                before, _last, has_more = cut
                if not has_more:
                    continue
                if before:
                    parts["COUNT"] = [_single(parts, "COUNT") - before]
                    line = f"{line.partition(':')[0]}:{_recur_body(parts)}"
        out.append(line)
    if all(contentline(line)[0] == "EXDATE" for line in out):
        # Nothing left to exclude them from.
        return ""
    return "\n".join(out)


def truncate_before(rule_text, dtstart, instant, tz=None, *, all_day=False):
    """Return *rule_text* rewritten so the series stops before *instant*.

    Used by the "this and all following occurrences" split. Each RRULE is cut
    on its own last occurrence: one that ends before *instant* keeps its bound,
    which a later one would revive up to the cut. UNTIL names the last
    occurrence kept, not the instant before the cut: that one is on the day of
    the first occurrence dropped, which the picker would show as the end of the
    series and write back.

    COUNT is dropped where a line is cut: RFC 5545 forbids COUNT and UNTIL in
    the same RRULE, and clients reject a rule that carries both.

    *instant* arrives as the clock of whoever made the cut shows it, while the
    rule is read in the series' zone, so UNTIL is written in UTC. An all-day
    series takes the bare date of the last day to keep: the picker shows a
    DATE-TIME on the reader's day, east of UTC the first day dropped, and
    saving it would bring that day back.
    """
    if parse(rule_text, dtstart, tz) is None:
        return rule_text
    anchor = dtstart.astimezone(tz) if tz else dtstart
    out = []
    for line in _rule_lines(rule_text):
        prop, _params, body = contentline(line)
        if prop != "RRULE":
            line = _with_dates(line, lambda date: date < instant, anchor.tzinfo)
            if line is not None:
                out.append(line)
            continue
        cut = _cut_line(body, anchor, instant)
        _before, last, has_more = cut or (0, None, True)
        if has_more:
            parts = _recur_parts(body)
            until = (last or instant - timedelta(seconds=1)).astimezone(UTC)
            if cut is None and "UNTIL" in parts:
                # Never walked to its end, which may well be the earlier one.
                bound = _until_instant(_single(parts, "UNTIL"), anchor.tzinfo)
                until = min(until, bound)
            parts.pop("COUNT", None)
            parts["UNTIL"] = [until.date() if all_day else until]
            line = f"{line.partition(':')[0]}:{_recur_body(parts)}"
        out.append(line)
    return "\n".join(out)


class SlotMove:
    """Where the slots of a series are once its start was moved.

    *before* and *after* are the series as ``(start, all_day, zone)``, the zone
    being the one its wall clock is read in: every occurrence moves as far as
    the first one did on that clock, so that one hour later stays one hour
    later on the other side of a clock change.

    *named* are the BY parts the rule sets itself, before and after: one that
    names its days (every Monday) or its hours gives the same ones whatever
    the series starts on, and only the rest of the slot moves.
    """

    def __init__(self, before, after, named=frozenset()):
        start, self.was_all_day, self.origin = before
        moved_start, self.all_day, self.zone = after
        self._old_start = self._wall(start)
        self._new_start = moved_start.astimezone(self.zone).replace(tzinfo=None)
        self._days = (
            timedelta()
            if not _DAY_PARTS.isdisjoint(named)
            else self._new_start.date() - self._old_start.date()
        )
        self._names_times = not named.isdisjoint(_TIMES_OF_DAY)
        inherited = {
            unit: getattr(self._new_start, unit) - getattr(self._old_start, unit)
            for part, unit in zip(
                _TIMES_OF_DAY, ("hour", "minute", "second"), strict=True
            )
            if part not in named
        }
        self._clock = timedelta(
            **{f"{unit}s": change for unit, change in inherited.items()}
        )

    def _wall(self, instant):
        zone = UTC if self.was_all_day else self.origin
        return instant.astimezone(zone).replace(tzinfo=None)

    def __call__(self, slot):
        wall = self._wall(slot)
        usual = datetime.combine(wall.date(), self._old_start.time())
        zone = UTC if self.was_all_day else self.origin
        # Compared in UTC: a wall clock that does not exist equals no instant.
        if usual.replace(tzinfo=zone).astimezone(UTC) == slot:
            # In the hour a clock change skips, the slot reads an hour late.
            wall = usual
        day = datetime.combine(wall.date(), time()) + self._days
        if self.all_day:
            return day.replace(tzinfo=UTC)
        clock = wall - datetime.combine(wall.date(), time())
        moved = day + clock + self._clock
        return moved.replace(tzinfo=self.zone).astimezone(UTC)

    def until(self, value):
        """An UNTIL value, still on the last day it was on.

        It is the end the picker shows, so a move leaves it alone - unless it
        names the very time of the last occurrence, which a later time of day
        would then put past it.
        """
        if not isinstance(value, datetime):
            if self.all_day:
                return value
            return _until_instant(value, self.zone)
        wall = self._wall(value) if value.tzinfo else value
        if self.all_day:
            if self.was_all_day:
                return wall.date()
            # The day of the last occurrence it lets through.
            late = self._names_times or wall.time() >= self._old_start.time()
            return wall.date() + self._days - timedelta(days=0 if late else 1)
        if self._names_times:
            # Any of the times it names may be that last occurrence's.
            if not self._clock:
                return value
            return (wall + self._clock).replace(tzinfo=self.zone).astimezone(UTC)
        if self._old_start.time() <= wall.time() < self._new_start.time():
            wall = datetime.combine(wall.date(), self._new_start.time())
            return wall.replace(tzinfo=self.zone).astimezone(UTC)
        return value


def _named_parts(body, other):
    """The BY parts two RRULEs both hold, with the same values: what they say
    themselves of their slots, rather than take from the start of the series."""
    parts, kept = _recur_parts(body) or {}, _recur_parts(other) or {}
    return frozenset(
        part
        for part, values in parts.items()
        if part.startswith("BY") and kept.get(part) == values
    )


class SeriesMove:
    """Where the slots of a series are once its start was moved.

    *before* and *after* are those of ``SlotMove``, *rule_text* and *other* the
    rule before and after. Each RRULE moves its own slots: one that names its
    hours keeps them, next to one that takes them from the start.
    """

    def __init__(self, before, after, rule_text, other):
        bodies, others = _rrule_bodies(rule_text), _rrule_bodies(other)
        if len(bodies) == len(others):
            named = list(map(_named_parts, bodies, others, strict=True))
        else:
            # Nothing tells which line became which.
            named = [frozenset()] * len(bodies)
        self.lines = [SlotMove(before, after, parts) for parts in named]
        self._other = SlotMove(before, after)
        self.all_day = self._other.all_day
        self._slots = None
        if len(set(named)) == 1:
            self._other = self.lines[0]
        elif named:
            start, _all_day, zone = before
            self._slots = [
                (line, self._walked(f"RRULE:{body}", start, zone))
                for line, body in zip(self.lines, bodies, strict=True)
            ]

    @staticmethod
    def _walked(line, start, zone):
        try:
            return {
                slot.astimezone(UTC)
                for slot in islice(parse(line, start, zone) or (), 2 * MAX_ITERATIONS)
            }
        except TypeError, ValueError, LookupError, OverflowError:
            return set()

    def __call__(self, slot):
        for line, slots in self._slots or ():
            if slot in slots:
                return line(slot)
        return self._other(slot)


def move_rule(rule_text, move, tz=None):
    """*rule_text* once the series moved by *move*, a ``SeriesMove``.

    The dates it names are slots of the series: left where they were, an
    excluded one would come back at the new time. *tz* is the zone the series
    had, which those that name none are read in.
    """
    out = []
    lines = iter(move.lines)
    for line in _rule_lines(rule_text):
        prop, params, body = contentline(line)
        if prop == "RRULE":
            own_move = next(lines)
            parts = _recur_parts(body)
            until = _single(parts, "UNTIL")
            moved = own_move.until(until) if until is not None else None
            if moved != until:
                parts["UNTIL"] = [moved]
                line = f"{line.partition(':')[0]}:{_recur_body(parts)}"
        elif body.strip().strip(","):
            line = f"{prop}{_moved_dates(body, params, move, tz or UTC)}"
        out.append(line)
    return "\n".join(out)


def _moved_dates(body, params, move, zone):
    """The parameters and value of an RDATE or EXDATE moved by *move*."""
    slots = [move(slot) for slot in _date_list_instants(body, params, zone)]
    if move.all_day:
        return ";VALUE=DATE:" + ",".join(f"{slot:%Y%m%d}" for slot in slots)
    values = _utc_values(body, slots)
    return f";VALUE=PERIOD:{values}" if "/" in values else f":{values}"


def is_simple_stepping(rule_text):
    """True when the series advances by a fixed timedelta.

    Gates the dtstart re-anchoring optimization in ``recurrence.py``, whose
    algebra assumes a constant step. BYDAY sets, calendar-dependent monthly and
    yearly stepping, extra RDATEs, and COUNT all break that assumption: moving
    dtstart forward and keeping the same COUNT would fabricate occurrences past
    the series' real end, since COUNT is measured from dtstart.
    """
    lines = _rule_lines(rule_text)
    if len(lines) != 1:
        return False
    parts = _rrule_parts(lines[0])
    if parts is None or _single(parts, "FREQ", "") not in _FIXED_STEP_FREQ:
        return False
    if "COUNT" in parts:
        return False
    return not any(key.startswith("BY") for key in parts)


def simple_stepping_frequency(rule_text):
    """Return ``(frequency, interval)`` for a rule ``is_simple_stepping``
    has already accepted, or ``None`` if INTERVAL isn't a valid integer.

    Callers must check ``is_simple_stepping`` first.
    """
    parts = _rrule_parts(_rule_lines(rule_text)[0])
    if parts is None:
        return None
    return _single(parts, "FREQ", "").lower(), int(_single(parts, "INTERVAL", 1))


def apply_rule(event, rule_text):
    """Set the authoritative rule on *event* and re-derive its index columns.

    The single writer of ``is_recurring`` and ``recurrence_until``. Every write
    path calls it; the structural test fails the build on any other assignment.
    Does not save - the caller owns the transaction.
    """
    event.recurrence_rule = rule_text or ""
    zone = _zone_from_name(event.timezone)
    # Text nothing can parse is not a series: marking it one leaves a master
    # with no bound, which no window query can ever prune, on every read.
    event.is_recurring = parse(event.recurrence_rule, event.start, zone) is not None
    if event.is_recurring:
        duration = (event.end - event.start) if event.end else None
        event.recurrence_until = last_occurrence_end(
            event.recurrence_rule,
            event.start,
            duration,
            zone,
        )
    else:
        event.recurrence_until = None
