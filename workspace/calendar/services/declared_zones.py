"""Read a VCALENDAR with the zones it declares, those alone, at a bounded cost.

A body may define a zone of its own (VTIMEZONE) by the rules of its offset
changes, and dateutil walks and remembers every change up to the date it is
asked about. icalendar also keeps such a zone for the life of the process,
under the name its sender chose, and answers the next body with it.
"""

import threading

import icalendar
from dateutil.tz.tz import _tzicalvtz
from icalendar.timezone import tzp
from icalendar.timezone.zoneinfo import ZONEINFO

from .rule_budget import Budget, meter

# Room for thirty of Outlook's zones, which start in 1601. The rest grows with
# the body: a feed looks a zone up several times per event.
ZONES_BUDGET = 20_000_000
ZONES_BUDGET_PER_CHARACTER = 10

# ``tzp`` is one per process.
_reading = threading.Lock()


class _MeteredZone(_tzicalvtz):
    def __init__(self, zone, budget):
        super().__init__(zone._tzid, zone._comps)
        self._budget = budget
        for observance in zone._comps:
            meter(observance.rrule, budget)

    def __deepcopy__(self, memo):
        return self

    def _find_comp(self, dt):
        # First, and always: a cached rule its budget stopped half-way keeps
        # its lock, and whoever asks it again waits forever.
        self._budget.spend(1)
        return super()._find_comp(dt)

    def _find_compdt(self, comp, dt):
        self._budget.spend(len(comp.rrule._cache) // 2)
        return super()._find_compdt(comp, dt)


class _DeclaredZones(ZONEINFO):
    def __init__(self, budget):
        self._budget = budget

    def create_timezone(self, tz):
        return _MeteredZone(super().create_timezone(tz), self._budget)


def read_vcalendar(text):
    """``icalendar.Calendar.from_ical`` for a body anyone may have written.

    A date whose zone takes too long to resolve raises ValueError when it is
    converted, as one icalendar cannot read does.
    """
    budget = Budget(ZONES_BUDGET + ZONES_BUDGET_PER_CHARACTER * len(text))
    with _reading:
        tzp.use(_DeclaredZones(budget))
        return icalendar.Calendar.from_ical(text)
