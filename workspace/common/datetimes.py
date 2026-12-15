"""Datetime parsing for values typed by a user or a model.

Naive strings ("2026-03-21T09:00") are the common case at those boundaries:
nobody types an offset. Interpreting them as UTC silently books meetings in
the wrong hour, so they are anchored in the caller's timezone instead.
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

# The last zone on Earth to reach a given date (UTC-12; the POSIX name has
# the sign inverted).
_LATEST_ZONE = ZoneInfo("Etc/GMT+12")

# "2026-10-04 00:30 (Europe/Paris)": the shape the AI tools print times in,
# which models copy verbatim into their next tool call.
_TRAILING_ZONE = re.compile(r"^(?P<dt>.+?)\s*\((?P<zone>[A-Za-z0-9_+\-/]+)\)$")

# The clocks a time of day can be read on, the first one the default.
TIME_FORMATS = ("24h", "12h")


def parse_local_datetime(value: str, tz):
    """Parse an ISO 8601 datetime, interpreting naive values in *tz*.

    A trailing ``(Area/City)`` zone name overrides *tz*. Returns ``None`` when
    the string cannot be parsed, so callers can report the bad input rather
    than raise.
    """
    if match := _TRAILING_ZONE.match(value):
        try:
            tz = ZoneInfo(match["zone"])
        except ZoneInfoNotFoundError, ValueError:
            return None
        value = match["dt"]
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def local_date_range(date_from: date, date_to: date, tz=None):
    """Return the aware ``[start, end)`` bounds spanning the inclusive local dates.

    Filtering with ``col__gte=start, col__lt=end`` selects the same rows as
    ``col__date__gte=date_from, col__date__lte=date_to`` but keeps the column
    bare, so the database can use an index on it; the ``__date`` lookup wraps
    the column in a timezone cast that no index matches. Days are taken in
    *tz*, the active timezone by default, which is also what ``__date`` and
    ``TruncDate`` use.
    """
    if tz is None:
        tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    end = timezone.make_aware(
        datetime.combine(date_to + timedelta(days=1), time.min), tz
    )
    return start, end


def localtime_or_utc(value, tz=None):
    """*value* in *tz* (the active zone by default), or in UTC when its time
    there is past what a ``datetime`` holds.

    Only an instant on the first or the last day of the calendar can be: a
    camera clock left at 9999-12-31 23:30 UTC reads the year 10000 in Tokyo,
    where ``timezone.localtime`` raises OverflowError. Its UTC date is that
    edge day, ``date.max`` (or ``date.min``), which is where it belongs.
    """
    try:
        return timezone.localtime(value, tz)
    except OverflowError:
        return value.astimezone(UTC)


def localdate_or_utc(value, tz=None):
    """The date of :func:`localtime_or_utc`: the day *value* falls on in
    *tz*, held to the days a ``date`` holds."""
    return localtime_or_utc(value, tz).date()


def earliest_local_date():
    """Today's date where it is earliest: the oldest date anyone has today.

    A date later than this is still in the future for somebody. For work
    that has to hold for every user at once whatever their zone, where the
    acting user's own ``localdate()`` would be one opinion among several.
    """
    return timezone.now().astimezone(_LATEST_ZONE).date()


def format_clock(value: datetime | time, time_format: str) -> str:
    """The time of day of *value* on a 24h ("09:05") or 12h ("9:05 AM") clock.

    The same shapes the browser prints for the user's ``time_format``, so a
    notification reads like the page it links to. A format outside
    TIME_FORMATS reads as the default.
    """
    if time_format != "12h":
        return f"{value.hour:02d}:{value.minute:02d}"
    period = "AM" if value.hour < 12 else "PM"
    return f"{value.hour % 12 or 12}:{value.minute:02d} {period}"
