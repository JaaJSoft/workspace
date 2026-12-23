"""Read a VCALENDAR with the zones it declares, those alone, at a bounded cost.

A body may define a zone of its own (VTIMEZONE) by the rules of its offset
changes, and dateutil walks every change up to the date it is asked about.
icalendar also keeps such a zone for the life of the process, under the name
its sender chose, and answers the next body with it.
"""

import threading
from datetime import tzinfo
from time import perf_counter

import icalendar
from icalendar.prop import vRecur
from icalendar.timezone import tzp
from icalendar.timezone.zoneinfo import ZONEINFO

# How long the dates of one body may take to resolve. Every event asks its zone
# several times: a large feed is given as much more as it is long.
SECONDS = 10
SECONDS_PER_CHARACTER = 1e-5
# No zone has more: a century of history is some thirty changes of rule.
MAX_OBSERVANCES = 200
MAX_RULES = 50

# ``tzp`` is one per process.
_reading = threading.Lock()


def _changes_rarely(rule):
    """Whether an RRULE is a zone's: a few days a year, at one time."""
    if not isinstance(rule, vRecur) or rule.get("FREQ") != ["YEARLY"]:
        return False
    # dateutil never leaves the year of an interval of zero.
    if any(interval < 1 for interval in rule.get("INTERVAL", ())):
        return False
    # "The Sunday from the 8th to the 14th of March" names several days.
    several = {part for part, values in rule.items() if len(values) > 1}
    if "BYDAY" in rule:
        return "BYMONTH" in rule and several <= {"BYMONTHDAY"}
    return not several


def _is_ordinary(zone):
    observances = zone.subcomponents
    rules = [part["RRULE"] for part in observances if "RRULE" in part]
    return (
        len(observances) <= MAX_OBSERVANCES
        and len(rules) <= MAX_RULES
        and all(map(_changes_rarely, rules))
        and not any("EXRULE" in part for part in observances)
    )


class _Allowance:
    """The time left to resolve the dates of one body."""

    def __init__(self, seconds):
        self.left = seconds


class _DeclaredZone(tzinfo):
    """A zone that raises ValueError once its body took too long to read.

    *zone* is None for one that is not worth walking at all.
    """

    def __init__(self, name, zone, allowance):
        # What ``ZoneInfo`` calls its name, and icalendar reads.
        self.key = name
        self._zone = zone
        self._allowance = allowance

    def __deepcopy__(self, memo):
        return self

    def _ask(self, question, dt):
        if self._zone is None or self._allowance.left <= 0:
            raise ValueError("the zone takes too long to walk")
        started = perf_counter()
        try:
            return getattr(self._zone, question)(dt)
        finally:
            self._allowance.left -= perf_counter() - started

    def utcoffset(self, dt):
        return self._ask("utcoffset", dt)

    def dst(self, dt):
        return self._ask("dst", dt)

    def tzname(self, dt):
        return self._ask("tzname", dt)


class _DeclaredZones(ZONEINFO):
    def __init__(self, allowance):
        self._allowance = allowance

    def create_timezone(self, tz):
        zone = super().create_timezone(tz) if _is_ordinary(tz) else None
        return _DeclaredZone(tz.tz_name, zone, self._allowance)


def read_vcalendar(text):
    """``icalendar.Calendar.from_ical`` for a body anyone may have written.

    A date whose zone takes too long to resolve raises ValueError when it is
    converted, as one icalendar cannot read does.
    """
    allowance = _Allowance(SECONDS + SECONDS_PER_CHARACTER * len(text))
    with _reading:
        tzp.use(_DeclaredZones(allowance))
        return icalendar.Calendar.from_ical(text)
