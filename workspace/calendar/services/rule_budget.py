"""Bound the work dateutil does to walk a recurrence rule.

Invitations, feeds and calendar clients all hand rules over, and dateutil
walks one until something matches. A rule nothing matches, or hardly ever,
keeps it busy for hours without yielding once, so counting occurrences bounds
nothing. ``meter`` counts the periods it goes through instead, each at what it
costs, and the walk raises ValueError once the budget is spent: what every
reader of a rule already takes for one it cannot walk.

dateutil has no hook for it. ``_iter`` is one generator that builds an
``_iterinfo`` and asks it for the days of each period: the metered rules run
that same code, handed an ``_iterinfo`` that counts. Looking for the next time
of day a rule names, it steps through hours, minutes or seconds inside one
period, and asks the rule's own tuples about each: those count as well.
"""

from types import FunctionType

from dateutil import rrule as engine

# A few tenths of a second at worst. A daily rule with conditions reaches a
# century, an hourly one several years.
RULE_BUDGET = 1_000_000

_PERIOD = 20
_TIME = 4
_LOOKUP = 4


class Budget:
    """Units of work left, about five to the microsecond."""

    __slots__ = ("left",)

    def __init__(self, units):
        self.left = units

    def spend(self, units):
        self.left -= units
        if self.left < 0:
            raise ValueError("it takes too long to walk")


class _MeteredTimes(tuple):
    """The hours, minutes or seconds a rule names."""

    budget = None

    def __contains__(self, value):
        self.budget.spend(_LOOKUP + len(self) // 8)
        return super().__contains__(value)


def _size(*lists):
    return sum(len(values or ()) for values in lists)


def _times_per_day(rule):
    """How many times of day each day of one period carries."""
    if rule._freq < engine.HOURLY:
        return len(rule._timeset)
    if rule._freq == engine.HOURLY:
        return len(rule._byminute) * len(rule._bysecond)
    return len(rule._bysecond) if rule._freq == engine.MINUTELY else 1


class _MeteredInfo(engine._iterinfo):
    def __init__(self, rule):
        super().__init__(rule)
        conditions = _size(
            rule._bymonth,
            rule._byweekno,
            rule._byyearday,
            rule._byweekday,
            rule._bynweekday,
            rule._byeaster,
            rule._bymonthday,
            rule._bynmonthday,
        )
        times = _times_per_day(rule)
        positions = _size(rule._bysetpos)
        self._per_day = 1 + conditions // 8 + times + positions
        self._per_period = _PERIOD + conditions + _TIME * positions + positions**2
        # From hours down, the times are built again at each period.
        if rule._freq >= engine.HOURLY:
            self._per_period += _TIME * times

    def _metered(self, days):
        _, start, end = days
        self.rrule.budget.spend(self._per_period + (end - start) * self._per_day)
        return days

    def ydayset(self, year, month, day):
        return self._metered(super().ydayset(year, month, day))

    def mdayset(self, year, month, day):
        return self._metered(super().mdayset(year, month, day))

    def wdayset(self, year, month, day):
        return self._metered(super().wdayset(year, month, day))

    def ddayset(self, year, month, day):
        return self._metered(super().ddayset(year, month, day))


class _MeteredRule(engine.rrule):
    _iter = FunctionType(
        engine.rrule._iter.__code__, {**vars(engine), "_iterinfo": _MeteredInfo}
    )


def meter(rules, budget):
    """Make every rule of the set *rules* spend from *budget* as it is walked.

    To call before anything is read from the set.
    """
    for rule in (*rules._rrule, *rules._exrule):
        rule.__class__ = _MeteredRule
        rule.budget = budget
        for name in ("_byhour", "_byminute", "_bysecond"):
            if values := getattr(rule, name):
                times = _MeteredTimes(values)
                times.budget = budget
                setattr(rule, name, times)
    return rules
