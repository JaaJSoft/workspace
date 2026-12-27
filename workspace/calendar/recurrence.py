import logging
from datetime import UTC, datetime, timedelta

from workspace.common.logging import scrub

from .services.recurrence_rule import (
    MAX_ITERATIONS,
    is_simple_stepping,
    parse,
    simple_stepping_frequency,
)
from .services.timezones import event_timezone

logger = logging.getLogger(__name__)

_STEP_DAYS = {"daily": 1, "weekly": 7}


def _anchor(master, floor, tz):
    """Series dtstart, advanced to about *floor* when that is safe.

    Iterating an rrule walks the series occurrence by occurrence from dtstart,
    so a years-old daily master costs hundreds of discarded iterations per
    expansion. Moving dtstart by a whole number of steps gives the exact same
    stream without the pre-window walk.

    That holds for DAILY and WEEKLY rules with no BY parts and no COUNT (COUNT
    is measured from dtstart, so moving it forward would fabricate
    occurrences past the real end of the series). They step whole local
    calendar days at the original local time, since a fixed timedelta would
    drift across DST transitions. Everything else keeps the true start and is
    bounded by the skip budget in ``occurrences_in_range``.
    """
    if not is_simple_stepping(master.recurrence_rule):
        return master.start
    frequency, interval = simple_stepping_frequency(master.recurrence_rule)
    dtstart = master.start.astimezone(tz or UTC)
    step = _STEP_DAYS[frequency] * interval
    days = (floor.astimezone(dtstart.tzinfo).date() - dtstart.date()).days
    if days <= 0:
        return dtstart
    anchored_date = dtstart.date() + timedelta(days=(days // step) * step)
    return datetime.combine(anchored_date, dtstart.time(), tzinfo=dtstart.tzinfo)


def _iteration_cap_warning(master, phase):
    logger.warning(
        "Recurrence rule exceeded %d iterations while %s, truncating: %s",
        MAX_ITERATIONS,
        phase,
        scrub(master.recurrence_rule),
    )


def _guarded(rule, master):
    """Iterate *rule*, stopping instead of raising on an unwalkable set.

    ``parse`` already pulls one occurrence so a set whose parts cannot be
    compared fails where it can degrade, but the comparison that raises is
    between whichever two candidates the merge happens to reach, so nothing
    guarantees the first one hits it. This is the second net: a rule that
    blows up half-way through truncates the series rather than the request.
    """
    try:
        yield from rule
    except (TypeError, ValueError, LookupError, OverflowError) as exc:
        logger.warning(
            "Recurrence rule became unwalkable, truncating: %s (%s)",
            scrub(master.recurrence_rule),
            scrub(str(exc)),
        )


def occurrences_in_range(master, range_start, range_end):
    """Yield occurrence start datetimes (aware UTC) overlapping the window.

    Two independent MAX_ITERATIONS budgets guard the walk: one for
    candidates before the window floor, one for candidates at or after it.
    Splitting them matters - a series the anchor could not reach
    (BY-qualified, monthly, yearly) still pays for walking its own history, and that walk must not
    steal budget from the in-window occurrences the caller actually wants.
    Only a series genuinely too dense to reach the window even after
    anchoring trips the first budget; only a series genuinely too dense
    inside the window trips the second.
    """
    duration = (master.end - master.start) if master.end else None
    # An occurrence starting before the window can still spill into it.
    window_floor = (range_start - duration) if duration else range_start

    tz = event_timezone(master)
    rule = parse(master.recurrence_rule, _anchor(master, window_floor, tz), tz)
    if rule is None:
        return

    skipped = 0
    considered = 0
    for dt in _guarded(rule, master):
        if dt < window_floor:
            skipped += 1
            if skipped > MAX_ITERATIONS:
                _iteration_cap_warning(master, "skipping to the window")
                return
            continue
        if dt >= range_end:
            break
        considered += 1
        if considered > MAX_ITERATIONS:
            _iteration_cap_warning(master, "expanding the window")
            return
        occ = dt.astimezone(UTC) if tz else dt
        if duration:
            if occ + duration > range_start:
                yield occ
        elif occ >= range_start:
            yield occ


def next_occurrences_after(master, after, limit=None):
    """Yield occurrence starts (aware UTC) at or after *after*, count-bounded.

    If `limit` is None, yields all remaining occurrences bounded only by the
    series' own end (its UNTIL/COUNT, if any) - callers that need to filter
    the stream (e.g. skipping exceptions) can take as many as they need
    rather than being capped up front.

    Two MAX_ITERATIONS budgets, for the same reason ``occurrences_in_range``
    has two. Delegating the skip to ``rule.xafter`` looks cheaper and is the
    trap: dateutil's own walk to *after* is unbounded, and a budget counting
    yielded items never fires while nothing is yielded.
    """
    tz = event_timezone(master)
    rule = parse(master.recurrence_rule, _anchor(master, after, tz), tz)
    if rule is None:
        return
    skipped = 0
    yielded = 0
    for dt in _guarded(rule, master):
        if dt < after:
            skipped += 1
            if skipped > MAX_ITERATIONS:
                _iteration_cap_warning(master, "skipping to the window")
                return
            continue
        if limit is not None and yielded >= limit:
            return
        yielded += 1
        if yielded > MAX_ITERATIONS:
            _iteration_cap_warning(master, "expanding the window")
            return
        yield dt.astimezone(UTC) if tz else dt


def absent_slots(master, slots):
    """Those of *slots* (aware UTC) the series is known not to have.

    The listings above stop quietly on a series too long to walk, which shows
    a little less of it. A slot past that point is not reported here: it may
    well exist, and what is absent gets refused or deleted.
    """
    awaited = sorted(slots)
    if not awaited:
        return set()
    tz = event_timezone(master)
    rule = parse(master.recurrence_rule, _anchor(master, awaited[0], tz), tz)
    if rule is None:
        return set()
    absent = set()
    awaited.reverse()
    try:
        for walked, dt in enumerate(rule):
            if walked >= 2 * MAX_ITERATIONS:
                return absent
            occurrence = dt.astimezone(UTC)
            while awaited and awaited[-1] < occurrence:
                absent.add(awaited.pop())
            while awaited and awaited[-1] == occurrence:
                awaited.pop()
            if not awaited:
                return absent
    except TypeError, ValueError, LookupError, OverflowError:
        return absent
    return absent.union(awaited)


def overlap_q(range_start, range_end):
    """Rows whose own time overlaps ``[range_start, range_end)``.

    A row without an end is an instant: it overlaps when it starts inside.
    """
    from django.db.models import Q

    return Q(start__lt=range_end) & (
        Q(end__gt=range_start) | Q(end__isnull=True, start__gte=range_start)
    )
