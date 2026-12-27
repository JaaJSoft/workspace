"""AI tools for the Calendar module."""

import json
import logging
import uuid as uuid_mod
from datetime import UTC, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import RunContext

from workspace.ai.tool_registry import ToolDeps, ToolError, ToolProvider, tool
from workspace.calendar.services.timezones import all_day_label, typed_day_label
from workspace.common.datetimes import parse_local_datetime
from workspace.common.logging import scrub
from workspace.users.queries import pickable_users

logger = logging.getLogger(__name__)

# Empty means "leave as is"; this sentinel means "empty it out". Editing a
# field to blank and not editing it at all are different intents, and a
# function-calling schema has no way to say "absent".
CLEAR = "none"

SCOPE_DESCRIPTION = (
    "Which occurrences this applies to. 'this' = the single occurrence at "
    "original_start, 'future' = that occurrence and every later one, 'all' = "
    "the whole series. Ignored for non-recurring events. NEVER guess: ask the "
    "user which one they mean before calling."
)
ORIGINAL_START_DESCRIPTION = (
    "The occurrence's own start, as returned in original_start by "
    "list_upcoming_events. Required when scope is 'this' or 'future' on a "
    "recurring event, ignored otherwise."
)
UPDATED_ORIGINAL_START_DESCRIPTION = (
    "The occurrence's own start, as returned in original_start by "
    "list_upcoming_events. Required on a recurring event when scope is 'this' "
    "or 'future', and when scope is 'all' with a new start or end: those are "
    "then the new times of that occurrence, and the whole series moves by the "
    "same amount."
)
CONFIRM_DESCRIPTION = (
    "Leave false on the first call: the user is shown the change and asked to "
    "confirm. Pass true only to repeat the identical call after they agreed."
)


class SearchEventsParams(BaseModel):
    query: str = Field(
        description="The search term to look for in event title, description "
        "and location, and in poll titles."
    )


class ListUpcomingEventsParams(BaseModel):
    days_ahead: int = Field(
        default=7, description="How many days ahead to look (default 7)."
    )
    limit: int = Field(
        default=20, description="Maximum number of events to return (default 20)."
    )


class CheckAvailabilityParams(BaseModel):
    start: str = Field(
        description="Start of the time range to check (ISO datetime, e.g. 2026-03-21T09:00)."
    )
    end: str = Field(
        description="End of the time range to check (ISO datetime, e.g. 2026-03-21T10:00)."
    )


class CreateEventParams(BaseModel):
    title: str = Field(max_length=255, description="The event title.")
    start: str = Field(
        description="Start datetime in ISO 8601 (e.g. 2026-07-05T14:00). "
        "Assumed to be in the user's timezone if no offset is given."
    )
    end: str = Field(
        default="",
        description="End datetime in ISO 8601. Optional.",
    )
    all_day: bool = Field(default=False, description="True for an all-day event.")
    location: str = Field(default="", max_length=255, description="Optional location.")
    description: str = Field(default="", description="Optional description or notes.")
    calendar: str = Field(
        default="",
        description="Name of the calendar to add the event to. If omitted, "
        "the user's first calendar is used.",
    )


class UpdateEventParams(BaseModel):
    event_id: uuid_mod.UUID = Field(
        description="UUID of the event, as returned by search_events, "
        "list_upcoming_events (event_id) or create_event."
    )
    scope: Literal["this", "future", "all"] = Field(description=SCOPE_DESCRIPTION)
    original_start: str = Field(
        default="", description=UPDATED_ORIGINAL_START_DESCRIPTION
    )
    title: str = Field(default="", max_length=255, description="New title. Optional.")
    start: str = Field(
        default="",
        description="New start datetime in ISO 8601 (e.g. 2026-07-05T14:00). "
        "Assumed to be in the user's timezone if no offset is given. Optional.",
    )
    end: str = Field(
        default="",
        description=f"New end datetime in ISO 8601, or '{CLEAR}' to drop the "
        "end time. Optional.",
    )
    location: str = Field(
        default="",
        max_length=255,
        description=f"New location, or '{CLEAR}' to clear it. Optional.",
    )
    description: str = Field(
        default="",
        description=f"New description, or '{CLEAR}' to clear it. Optional.",
    )
    attendees: list[str] = Field(
        default_factory=list,
        description="Exact usernames of the people invited to the event. "
        "Replaces the invited accounts, so include the ones already invited "
        "unless you mean to remove them; external guests invited by email are "
        f"kept. ['{CLEAR}'] removes everyone, external guests included. "
        "Omit to leave the guest list untouched.",
    )
    confirm: bool = Field(default=False, description=CONFIRM_DESCRIPTION)


class CancelEventParams(BaseModel):
    event_id: uuid_mod.UUID = Field(
        description="UUID of the event, as returned by search_events, "
        "list_upcoming_events (event_id) or create_event."
    )
    scope: Literal["this", "future", "all"] = Field(description=SCOPE_DESCRIPTION)
    original_start: str = Field(default="", description=ORIGINAL_START_DESCRIPTION)
    confirm: bool = Field(default=False, description=CONFIRM_DESCRIPTION)


class RespondToInvitationParams(BaseModel):
    event_id: uuid_mod.UUID = Field(
        description="UUID of the event the user was invited to."
    )
    response: Literal["accepted", "declined"] = Field(
        description="The user's answer to the invitation."
    )
    confirm: bool = Field(default=False, description=CONFIRM_DESCRIPTION)


class CreatePollParams(BaseModel):
    title: str = Field(max_length=255, description="What the poll is about.")
    slots: list[str] = Field(
        description="The candidate start datetimes in ISO 8601 (e.g. "
        "2026-07-05T14:00), 2 to 20 of them. Assumed to be in the user's "
        "timezone if no offset is given."
    )
    duration_minutes: int = Field(
        default=60, description="How long each candidate slot lasts (default 60)."
    )
    description: str = Field(default="", description="Optional extra context.")
    invitees: list[str] = Field(
        default_factory=list,
        description="Exact usernames to invite to vote. Optional; the poll can "
        "also be shared by link afterwards.",
    )


class GetPollResultsParams(BaseModel):
    poll_id: uuid_mod.UUID = Field(
        description="UUID of the poll, as returned by search_events or create_poll."
    )


def _writable_event(user, event_id):
    """Return the event *user* is allowed to write, or raise :class:`ToolError`.

    Reads go through ``visible_events_q`` so an
    event the user cannot see is indistinguishable from one that does not
    exist, and the write check refuses events on external calendars — an
    edit there is reverted by the next feed sync, after the tool has already
    told the user it worked.
    """
    from workspace.calendar.models import Event
    from workspace.calendar.queries import visible_events_q
    from workspace.calendar.services.event_scope import EventScopeError, assert_writable

    event = (
        Event.objects.filter(visible_events_q(user), uuid=event_id)
        .select_related("calendar")
        .first()
    )
    if event is None:
        raise ToolError("no event with that id, or you cannot see it.")
    try:
        assert_writable(event, user)
    except EventScopeError as exc:
        raise ToolError(str(exc.detail)) from None
    return event


def _resolve_occurrence(event, scope, raw, user_tz, *, moves=False):
    """Return the ``original_start`` of a scoped edit of *event*.

    ``None`` means the edit does not need one: a non-recurring event where
    scope is moot, or a whole series whose dates stay. One that *moves* the
    series does, because the new dates are those of one of its occurrences:
    taken for the start of the series, they would erase the earlier ones.
    """

    from workspace.calendar.recurrence import occurrences_in_range
    from workspace.calendar.services.event_scope import names_occurrence

    if scope == "all" and not moves:
        return None
    if not (event.is_recurring or raw.strip()):
        return None
    if not raw.strip():
        change = " with a new start or end" if scope == "all" else ""
        raise ToolError(
            f"original_start is required for scope={scope}{change}. Take it from "
            "the occurrence's original_start in list_upcoming_events."
        )
    occurrence = parse_local_datetime(raw.strip(), user_tz)
    if occurrence is None:
        raise ToolError(
            f'could not parse original_start "{raw}". '
            "Use ISO format like 2026-07-05T14:00"
        )
    if event.all_day:
        occurrence = typed_day_label(occurrence)
    if not event.is_recurring:
        return occurrence if names_occurrence(event, occurrence) else None
    # An instant that is not on the series grid would materialize an
    # exception nothing ever matches: the write succeeds and changes nothing
    # the user can see.
    window_end = occurrence + timedelta(seconds=1)
    if not any(
        occ == occurrence for occ in occurrences_in_range(event, occurrence, window_end)
    ):
        raise ToolError(
            f"{occurrence.isoformat()} is not an occurrence of this series. "
            "Take original_start from list_upcoming_events rather than computing it."
        )
    return occurrence


def _resolve_usernames(names):
    """Return the user ids of a list of exact usernames.

    An unknown name is reported rather than dropped: silently inviting four
    people out of five is worse than inviting nobody.
    """
    from django.db.models import Q

    wanted = [n.strip() for n in names if n.strip()]
    if not wanted:
        return []

    lookup = Q()
    for name in wanted:
        lookup |= Q(username__iexact=name)
    found = {u.username.lower(): u.id for u in pickable_users().filter(lookup)}
    unknown = sorted({n for n in wanted if n.lower() not in found})
    if unknown:
        raise ToolError(
            f"no active user named {', '.join(unknown)}. "
            "Use search_users to find the exact username."
        )
    return sorted({found[n.lower()] for n in wanted})


def _describe_scope(event, scope, original_start):
    """Human phrasing of what a scoped write will touch."""
    if not event.is_recurring and original_start is None:
        return ""
    return {
        "this": " (this occurrence only)",
        "future": " (this occurrence and all later ones)",
        "all": " (the whole recurring series)",
    }[scope]


def _local_clock(value, tz):
    from workspace.calendar.upcoming import event_instant

    return event_instant(value).astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _event_time_text(value, all_day, tz):
    """A stored start/end as the model should read it.

    Timed values are wall-clock times in the user's zone. All-day values are
    the bare day label: shifting their UTC midnight into the zone would name
    the previous day west of UTC.
    """
    if value is None:
        return ""
    if all_day:
        return value.astimezone(UTC).date().isoformat()
    return value.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _all_day_overlap_q(start, end, tz):
    """Q for all-day rows covering a local day the ``[start, end)`` range touches.

    All-day rows are day labels, not instants: an all-day event on 21 March
    does not overlap 22 March 08:00 in Tokyo even though its UTC span
    reaches 23:00 UTC on the 21st, and it does cover 21 March 20:00 in New
    York although that is already the 22nd in UTC.
    """
    from django.db.models import Q

    first, after_last = _all_day_window(start, end, tz)
    return Q(all_day=True, start__lt=after_last) & (
        Q(start__gte=first) | Q(end__gt=first)
    )


def _all_day_window(start, end, tz):
    """UTC-midnight labels bounding the local days ``[start, end)`` touches."""

    last_moment = end - timedelta(microseconds=1)
    first = all_day_label(start.astimezone(tz).date())
    after_last = all_day_label(last_moment.astimezone(tz).date()) + timedelta(days=1)
    return first, after_last


class CalendarToolProvider(ToolProvider):
    @tool(
        badge_icon="🔍",
        badge_label="Searched events",
        badge_running_label="Searching events",
        detail_key="query",
        concurrent=True,
    )
    def search_events(self, ctx: RunContext[ToolDeps], args: SearchEventsParams) -> str:
        """Search your calendar events by title, description or location, and \
scheduling polls by title. Returns up to 20 matches with title, date, calendar, \
and location. Call this when the user asks about upcoming events, meetings, or \
scheduling polls."""
        user = ctx.deps.user
        query = args.query.strip()
        if not query:
            raise ToolError("query is required")

        from workspace.calendar.models import Poll
        from workspace.calendar.services.event_search import search_events_qs
        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)

        # Cap the combined event+poll payload at the documented 20 matches,
        # giving events priority and letting polls fill the remaining budget.
        events = list(search_events_qs(user, query).select_related("calendar")[:20])

        poll_limit = min(10, 20 - len(events))
        polls = Poll.objects.filter(created_by=user, title__ficontains=query).order_by(
            "-created_at"
        )[:poll_limit]

        results = []
        for e in events:
            entry = {
                "type": "event",
                "uuid": str(e.uuid),
                "title": e.title,
                "calendar": e.calendar.name if e.calendar else "",
                "start": _event_time_text(e.start, e.all_day, user_tz),
                "end": _event_time_text(e.end, e.all_day, user_tz),
                "all_day": e.all_day,
            }
            if e.location:
                entry["location"] = e.location
            results.append(entry)

        for p in polls:
            results.append(
                {
                    "type": "poll",
                    "uuid": str(p.uuid),
                    "title": p.title,
                    "status": p.status,
                    "created_at": p.created_at.astimezone(user_tz).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                }
            )

        if not results:
            return f'No events or polls found matching "{query}".'
        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="\U0001f4c5",
        badge_label="Checked availability",
        badge_running_label="Checking availability",
        concurrent=True,
    )
    def check_availability(
        self, ctx: RunContext[ToolDeps], args: CheckAvailabilityParams
    ) -> str:
        """Check whether the user is available (free) during a given time range. \
Call this when the user asks if they are free, available, or have any events during a specific period."""
        user = ctx.deps.user
        from datetime import datetime, time

        from django.db.models import Q

        from workspace.calendar.models import Event
        from workspace.calendar.queries import visible_calendar_ids
        from workspace.calendar.recurrence import occurrences_in_range
        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)

        start = parse_local_datetime(args.start.strip(), user_tz)
        if start is None:
            raise ToolError(
                f'could not parse start datetime "{args.start}". Use ISO format like 2026-03-21T09:00'
            )
        end = parse_local_datetime(args.end.strip(), user_tz)
        if end is None:
            raise ToolError(
                f'could not parse end datetime "{args.end}". Use ISO format like 2026-03-21T10:00'
            )

        if end <= start:
            raise ToolError("end must be after start")

        # All calendars visible to the user (owned + subscribed)
        cal_ids = visible_calendar_ids(user)
        if not cal_ids:
            return json.dumps(
                {
                    "available": True,
                    "events": [],
                    "message": "No calendars found — user is free.",
                }
            )

        # Non-recurring events overlapping the range: timed rows by instant,
        # all-day rows by the local days the range covers.
        time_overlap = Q(all_day=False, start__lt=end) & (
            Q(end__gt=start) | Q(end__isnull=True, start__gte=start)
        ) | _all_day_overlap_q(start, end, user_tz)
        non_recurring_qs = (
            Event.objects.filter(
                calendar_id__in=cal_ids,
                is_recurring=False,
                recurrence_parent__isnull=True,
                is_cancelled=False,
            )
            .filter(time_overlap)
            .select_related("calendar")
            .order_by("start")
        )

        def conflict(title, ev_start, ev_end, all_day, calendar):
            return {
                "title": title,
                "start": _event_time_text(ev_start, all_day, user_tz),
                "end": _event_time_text(ev_end, all_day, user_tz) or None,
                "all_day": all_day,
                "calendar": calendar.name,
                # Sort key only, dropped before returning.
                "_at": all_day_window_start(ev_start) if all_day else ev_start,
            }

        def all_day_window_start(label):
            return datetime.combine(
                label.astimezone(UTC).date(), time.min, tzinfo=user_tz
            )

        conflicts = []
        for ev in non_recurring_qs:
            conflicts.append(
                conflict(ev.title, ev.start, ev.end, ev.all_day, ev.calendar)
            )

        # Recurring masters — expand occurrences in range
        masters_qs = Event.objects.filter(
            calendar_id__in=cal_ids,
            is_recurring=True,
            recurrence_parent__isnull=True,
            is_cancelled=False,
        ).select_related("calendar")

        # Occurrences an exception replaces: cancelled ones, and moved ones,
        # which the loop below reports at their new time instead.
        master_ids = [m.uuid for m in masters_qs]
        exc_replaced = set()
        if master_ids:
            for exc in Event.objects.filter(
                recurrence_parent_id__in=master_ids,
                original_start__isnull=False,
            ):
                exc_replaced.add(
                    (str(exc.recurrence_parent_id), exc.original_start.isoformat())
                )

            # Materialized non-cancelled exceptions overlapping range
            for exc in (
                Event.objects.filter(
                    recurrence_parent_id__in=master_ids,
                    is_cancelled=False,
                )
                .filter(time_overlap)
                .select_related("calendar")
            ):
                conflicts.append(
                    conflict(exc.title, exc.start, exc.end, exc.all_day, exc.calendar)
                )

        all_day_window = _all_day_window(start, end, user_tz)
        for master in masters_qs:
            window = all_day_window if master.all_day else (start, end)
            for occ_start in occurrences_in_range(master, *window):
                key = (str(master.uuid), occ_start.isoformat())
                if key in exc_replaced:
                    continue
                duration = (master.end - master.start) if master.end else None
                occ_end = (occ_start + duration) if duration else None
                conflicts.append(
                    conflict(
                        master.title,
                        occ_start,
                        occ_end,
                        master.all_day,
                        master.calendar,
                    )
                )

        conflicts.sort(key=lambda e: e["_at"])
        for entry in conflicts:
            del entry["_at"]

        if not conflicts:
            start_str = start.astimezone(user_tz).strftime("%Y-%m-%d %H:%M")
            end_str = end.astimezone(user_tz).strftime("%Y-%m-%d %H:%M")
            return json.dumps(
                {
                    "available": True,
                    "events": [],
                    "message": f"User is free from {start_str} to {end_str}.",
                }
            )

        return json.dumps(
            {
                "available": False,
                "events": conflicts,
                "message": f"{len(conflicts)} event(s) found in this time range.",
            },
            ensure_ascii=False,
        )

    @tool(
        badge_icon="📅",
        badge_label="Listed calendars",
        badge_running_label="Listing calendars",
        concurrent=True,
    )
    def list_calendars(self, ctx: RunContext[ToolDeps]) -> str:
        """List the user's own calendars (the ones you can add events to). \
Call this before create_event when the user names a specific calendar, \
or when the user asks which calendars they have."""
        user = ctx.deps.user
        from workspace.calendar.queries import visible_calendars

        owned, _ = visible_calendars(user)
        calendars = [{"name": c.name, "color": c.color} for c in owned]
        if not calendars:
            return "You have no calendars yet."
        return json.dumps(calendars, ensure_ascii=False)

    @tool(
        badge_icon="📅",
        badge_label="Checked agenda",
        badge_running_label="Checking agenda",
        concurrent=True,
    )
    def list_upcoming_events(
        self, ctx: RunContext[ToolDeps], args: ListUpcomingEventsParams
    ) -> str:
        """List the user's upcoming events, including recurring occurrences. \
Call this when the user asks what is coming up, what they have this week, or \
about their next events. For a keyword lookup use search_events; to check \
whether a specific time range is free use check_availability. Each entry \
carries the event_id (and, for a recurring occurrence, its original_start) \
that update_event and cancel_event take."""
        user = ctx.deps.user

        from django.utils import timezone

        from workspace.calendar.services.event_listing import current_and_next
        from workspace.users.services.settings import get_user_timezone

        now = timezone.now()
        limit = max(1, min(args.limit, 100))
        days_ahead = max(1, args.days_ahead)
        cutoff = now + timedelta(days=days_ahead)

        # Tools run in a worker where the active zone is UTC, not the user's:
        # the zone decides which all-day events still count as today.
        user_tz = get_user_timezone(user)
        listed = current_and_next(user, now, limit, tz=user_tz)

        results = []
        for row in listed:
            # The spot the list is ordered by. Judged on another one, an
            # all-day row could take a place within the limit and be left
            # out here, hiding a row of the window.
            if row.position[0] > cutoff:
                break
            e = row.data
            if e["is_all_day"]:
                # Already the bare day label; a clock time would be UTC
                # midnight shifted into the user's zone, not the event's day.
                start_text, end_text = e["start"], e.get("end") or ""
            else:
                start_text = _local_clock(e["start"], user_tz)
                end_text = _local_clock(e["end"], user_tz) if e.get("end") else ""
            entry = {
                "event_id": e["uuid"],
                "title": e["title"],
                "start": start_text,
                "end": end_text,
                "all_day": e["is_all_day"],
                "location": e.get("location", ""),
                # None for an event the user is only invited to.
                "calendar": (e["calendar"] or {}).get("name", ""),
            }
            if e.get("is_recurring"):
                entry["recurring"] = True
                entry["original_start"] = e.get("original_start") or e["start"]
            results.append(entry)

        if not results:
            return f"No events in the next {days_ahead} day(s)."
        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="➕",
        badge_label="Added to calendar",
        badge_running_label="Adding to calendar",
        detail_key="title",
    )
    def create_event(self, ctx: RunContext[ToolDeps], args: CreateEventParams) -> str:
        """Create a new event in the user's calendar. \
Call this when the user asks to add, create, schedule, or book an event, \
meeting, or appointment. Creates a single (non-recurring) event. If the user \
names a calendar, pass it in `calendar`; call list_calendars first if unsure."""
        user = ctx.deps.user
        from django.utils import timezone as dj_tz

        from workspace.calendar.models import Calendar, Event
        from workspace.calendar.queries import visible_calendars
        from workspace.users.services.settings import get_user_timezone

        title = args.title.strip()
        if not title:
            raise ToolError("title is required")

        user_tz = get_user_timezone(user)

        start = parse_local_datetime(args.start.strip(), user_tz)
        if start is None:
            raise ToolError(
                f'could not parse start datetime "{args.start}". '
                "Use ISO format like 2026-07-05T14:00"
            )

        end = None
        if args.end.strip():
            end = parse_local_datetime(args.end.strip(), user_tz)
            if end is None:
                raise ToolError(
                    f'could not parse end datetime "{args.end}". '
                    "Use ISO format like 2026-07-05T15:00"
                )
            if end <= start:
                raise ToolError("end must be after start")

        if args.all_day:
            start, end = typed_day_label(start), typed_day_label(end)
            if end is not None and end <= start:
                # Two times on one day ("09:00 to 17:00"): that day.
                end = start + timedelta(days=1)
        elif start <= dj_tz.now():
            raise ToolError("start must be in the future")

        owned, _ = visible_calendars(user)
        owned_list = list(owned)
        requested = args.calendar.strip()
        if requested:
            calendar = next(
                (c for c in owned_list if c.name.lower() == requested.lower()),
                None,
            )
            if calendar is None:
                names = ", ".join(c.name for c in owned_list) or "(none)"
                raise ToolError(
                    f'no calendar named "{requested}". Your calendars: {names}'
                )
        elif owned_list:
            calendar = owned_list[0]
        else:
            calendar, _ = Calendar.objects.get_or_create(owner=user, name="Perso")

        event = Event.objects.create(
            calendar=calendar,
            owner=user,
            title=title,
            description=args.description.strip(),
            start=start,
            end=end,
            all_day=args.all_day,
            location=args.location.strip(),
            source=Event.Source.MANUAL,
        )
        logger.info(
            "AI created event %s in calendar %s for %s",
            scrub(title),
            scrub(calendar.name),
            scrub(user.username),
        )
        when = _event_time_text(start, args.all_day, user_tz)
        return (
            f'Created event "{title}" in calendar "{calendar.name}" '
            f"on {when} (id: {event.uuid})."
        )

    @tool(
        badge_icon="✏️",
        badge_label="Updated event",
        badge_running_label="Updating event",
        detail_key="title",
    )
    def update_event(self, ctx: RunContext[ToolDeps], args: UpdateEventParams) -> str:
        """Change an existing event: its title, time, location, description or \
guest list. Call this when the user wants to move, rename, re-locate or re-staff \
something already in their calendar — never re-create the event with create_event, \
which leaves the old one behind. You must pass `scope`; on a recurring event ask \
the user whether they mean this occurrence, this one and the following, or the \
whole series before choosing. Only the owner can edit, and events from an external \
(subscribed ICS) calendar cannot be edited at all."""
        user, context = ctx.deps.user, ctx.deps.context
        from workspace.ai.services.confirmation import request_confirmation
        from workspace.calendar.services import event_scope
        from workspace.users.services.settings import get_user_timezone

        event = _writable_event(user, args.event_id)

        user_tz = get_user_timezone(user)
        original_start = _resolve_occurrence(
            event,
            args.scope,
            args.original_start,
            user_tz,
            moves=bool(args.start.strip() or args.end.strip()),
        )

        data = {}
        if args.title.strip():
            data["title"] = args.title.strip()
        if args.start.strip():
            start = parse_local_datetime(args.start.strip(), user_tz)
            if start is None:
                raise ToolError(
                    f'could not parse start datetime "{args.start}". '
                    "Use ISO format like 2026-07-05T14:00"
                )
            data["start"] = start
        if args.end.strip():
            if args.end.strip().lower() == CLEAR:
                data["end"] = None
            else:
                end = parse_local_datetime(args.end.strip(), user_tz)
                if end is None:
                    raise ToolError(
                        f'could not parse end datetime "{args.end}". '
                        "Use ISO format like 2026-07-05T15:00"
                    )
                data["end"] = end
        if args.location.strip():
            data["location"] = (
                "" if args.location.strip().lower() == CLEAR else args.location.strip()
            )
        if args.description.strip():
            data["description"] = (
                ""
                if args.description.strip().lower() == CLEAR
                else args.description.strip()
            )
        if args.attendees:
            if [a.strip().lower() for a in args.attendees] == [CLEAR]:
                data["member_ids"] = []
                data["guests"] = []
            else:
                member_ids = _resolve_usernames(args.attendees)
                data["member_ids"] = member_ids

        if not data:
            raise ToolError("nothing to change — pass at least one field to update.")

        if event.all_day:
            for field in ("start", "end"):
                if data.get(field) is not None:
                    data[field] = typed_day_label(data[field])

        # The new end must beat the new start, and either side may be the one
        # already stored. A scoped edit writes a row anchored on
        # original_start, not on the master's own start, and rebuilds its end
        # from the series duration — so on that path the master's stored
        # start and end both say nothing about the row being written.
        new_start = data.get("start", original_start or event.start)
        if "end" in data:
            new_end = data["end"]
        elif original_start is None:
            new_end = event.end
        else:
            new_end = None
        if new_end and new_start and new_end <= new_start:
            raise ToolError("end must be after start")

        # A guest-list change is externally visible whether or not the event
        # recurs: sync_members notifies everyone added and everyone removed,
        # and no confirmation afterwards un-sends those.
        touches_guests = "member_ids" in data or "guests" in data
        if (event.is_recurring or touches_guests) and not args.confirm:
            return request_confirmation(
                context,
                f'Update "{event.title}"{_describe_scope(event, args.scope, original_start)}?',
            )

        try:
            written = event_scope.update_event(
                event, data, user, scope=args.scope, original_start=original_start
            )
        except event_scope.EventScopeError as exc:
            raise ToolError(str(exc.detail)) from None

        logger.info(
            "AI updated event %s for %s (scope=%s)",
            scrub(written.title),
            scrub(user.username),
            args.scope,
        )
        when = _event_time_text(written.start, written.all_day, user_tz)
        return (
            f'Updated "{written.title}"{_describe_scope(event, args.scope, original_start)} — '
            f"now on {when} (id: {written.uuid})."
        )

    @tool(
        badge_icon="🗑️",
        badge_label="Cancelled event",
        badge_running_label="Cancelling event",
    )
    def cancel_event(self, ctx: RunContext[ToolDeps], args: CancelEventParams) -> str:
        """Cancel an event: remove it from the calendar and tell the guests. \
Call this when the user says a meeting is off, cancelled, or should be deleted. \
You must pass `scope`; on a recurring event ask the user whether they mean to skip \
this one occurrence, end the series from here on, or delete it entirely — deleting \
a whole weekly meeting when they wanted to skip one Monday cannot be undone. Only \
the owner can cancel, and events from an external (subscribed ICS) calendar cannot \
be cancelled at all."""
        user, context = ctx.deps.user, ctx.deps.context
        from workspace.ai.services.confirmation import request_confirmation
        from workspace.calendar.services import event_scope
        from workspace.users.services.settings import get_user_timezone

        event = _writable_event(user, args.event_id)

        user_tz = get_user_timezone(user)
        original_start = _resolve_occurrence(
            event, args.scope, args.original_start, user_tz
        )

        if not args.confirm:
            return request_confirmation(
                context,
                f'Cancel "{event.title}"{_describe_scope(event, args.scope, original_start)}?',
            )

        title = event.title
        try:
            event_scope.cancel_event(
                event, user, scope=args.scope, original_start=original_start
            )
        except event_scope.EventScopeError as exc:
            raise ToolError(str(exc.detail)) from None

        logger.info(
            "AI cancelled event %s for %s (scope=%s)",
            scrub(title),
            scrub(user.username),
            args.scope,
        )
        if original_start:
            day = _event_time_text(original_start, event.all_day, user_tz)[:10]
        if args.scope == "this" and original_start:
            return f'Cancelled the occurrence of "{title}" on {day}.'
        if args.scope == "future" and original_start:
            return f'Ended the "{title}" series from {day} onwards.'
        return f'Cancelled "{title}". Any guests have been notified.'

    @tool(
        badge_icon="✉️",
        badge_label="Answered invitation",
        badge_running_label="Answering invitation",
    )
    def respond_to_invitation(
        self, ctx: RunContext[ToolDeps], args: RespondToInvitationParams
    ) -> str:
        """Accept or decline an invitation the user has received. Call this when \
the user says yes or no to a meeting someone else organised. The answer leaves the \
workspace — the organiser is notified, and for an invitation that arrived by email \
an iCalendar reply is sent back to them — so it always needs the user's explicit \
confirmation first."""
        user, context = ctx.deps.user, ctx.deps.context
        from workspace.ai.services.confirmation import request_confirmation
        from workspace.calendar.models import Event
        from workspace.calendar.queries import visible_events_q
        from workspace.calendar.services import invitations

        event = Event.objects.filter(visible_events_q(user), uuid=args.event_id).first()
        if event is None:
            raise ToolError("no event with that id, or you cannot see it.")

        verb = "Accept" if args.response == "accepted" else "Decline"
        if not args.confirm:
            return request_confirmation(
                context,
                f'{verb} the invitation to "{event.title}"? '
                "The organiser will be told.",
            )

        try:
            invitations.respond_to_invitation(event.uuid, user, args.response)
        except invitations.NotInvitedError:
            raise ToolError(
                f'you are not on the guest list of "{event.title}".'
            ) from None

        logger.info(
            "AI answered invitation %s as %s for %s",
            scrub(event.title),
            args.response,
            scrub(user.username),
        )
        return f'Invitation to "{event.title}" {args.response}. The organiser was notified.'

    @tool(
        badge_icon="🗳️",
        badge_label="Created poll",
        badge_running_label="Creating poll",
        detail_key="title",
    )
    def create_poll(self, ctx: RunContext[ToolDeps], args: CreatePollParams) -> str:
        """Create a scheduling poll so invitees can vote on which of several \
candidate slots suits them. Call this when the user wants to FIND a time rather \
than book one — "when can we all meet", "propose a few slots to the team". Use \
check_availability first to pick candidate slots the user is actually free for. \
Once the votes are in, get_poll_results reports the winner and the user turns it \
into an event."""
        user = ctx.deps.user

        from django.contrib.auth import get_user_model
        from django.db import transaction
        from django.utils import timezone as dj_tz
        from django.utils.translation import gettext as _

        from workspace.calendar.models import Poll, PollInvitee, PollSlot
        from workspace.calendar.services.notifications import notify_in_languages
        from workspace.users.services.settings import get_user_timezone

        title = args.title.strip()
        if not title:
            raise ToolError("title is required")

        user_tz = get_user_timezone(user)
        duration = max(1, min(args.duration_minutes, 24 * 60))

        starts = []
        for raw in args.slots:
            parsed = parse_local_datetime(raw.strip(), user_tz)
            if parsed is None:
                raise ToolError(
                    f'could not parse slot "{raw}". '
                    "Use ISO format like 2026-07-05T14:00"
                )
            starts.append(parsed)

        starts = sorted(set(starts))
        if len(starts) < 2:
            raise ToolError("a poll needs at least 2 distinct candidate slots.")
        if len(starts) > 20:
            raise ToolError("a poll takes at most 20 candidate slots.")
        if starts[0] <= dj_tz.now():
            raise ToolError("candidate slots must be in the future")

        invitee_ids = _resolve_usernames(args.invitees)
        invitees = [uid for uid in invitee_ids if uid != user.id]

        with transaction.atomic():
            poll = Poll.objects.create(
                title=title,
                description=args.description.strip(),
                created_by=user,
            )
            PollSlot.objects.bulk_create(
                [
                    PollSlot(
                        poll=poll,
                        start=start,
                        end=start + timedelta(minutes=duration),
                        position=i,
                    )
                    for i, start in enumerate(starts)
                ]
            )
            if invitees:
                PollInvitee.objects.bulk_create(
                    [PollInvitee(poll=poll, user_id=uid) for uid in invitees],
                    ignore_conflicts=True,
                )

        if invitees:
            recipients = list(get_user_model().objects.filter(id__in=invitees))
            notify_in_languages(
                recipients=recipients,
                message=lambda: (
                    _('Poll invitation: "%(title)s"') % {"title": poll.title},
                    _("%(user)s invited you to vote on a poll.")
                    % {"user": user.username},
                ),
                url=f"/calendar?poll={poll.pk}",
                actor=user,
                source=poll,
            )

        logger.info(
            "AI created poll %s with %d slots for %s",
            scrub(title),
            len(starts),
            scrub(user.username),
        )
        listed = ", ".join(
            s.astimezone(user_tz).strftime("%Y-%m-%d %H:%M") for s in starts
        )
        return (
            f'Created poll "{title}" with {len(starts)} slots ({listed}) '
            f"(id: {poll.uuid})."
        )

    @tool(
        badge_icon="📊",
        badge_label="Read poll results",
        badge_running_label="Reading poll results",
        concurrent=True,
    )
    def get_poll_results(
        self, ctx: RunContext[ToolDeps], args: GetPollResultsParams
    ) -> str:
        """Report where a scheduling poll stands: every candidate slot with who \
voted yes, maybe or no, and which slot is currently winning. Call this when the \
user asks how a poll is going, who has answered, or which slot works best."""
        user = ctx.deps.user
        from django.db.models import Count, Q

        from workspace.calendar.models import Poll, PollInvitee, PollSlot, PollVote
        from workspace.users.services.settings import get_user_timezone

        poll = (
            Poll.objects.filter(uuid=args.poll_id).select_related("created_by").first()
        )
        if poll is None:
            raise ToolError("no poll with that id.")
        is_participant = (
            poll.created_by_id == user.id
            or PollInvitee.objects.filter(poll=poll, user=user).exists()
            or PollVote.objects.filter(slot__poll=poll, user=user).exists()
        )
        if not is_participant:
            raise ToolError("no poll with that id, or you have no access to it.")

        user_tz = get_user_timezone(user)
        slots = (
            PollSlot.objects.filter(poll=poll)
            .annotate(
                yes_count=Count("votes", filter=Q(votes__choice="yes")),
                maybe_count=Count("votes", filter=Q(votes__choice="maybe")),
                no_count=Count("votes", filter=Q(votes__choice="no")),
            )
            .order_by("position", "start")
        )

        voters_by_slot = {}
        for vote in PollVote.objects.filter(slot__poll=poll).select_related("user"):
            who = vote.user.username if vote.user else (vote.guest_name or "guest")
            voters_by_slot.setdefault(vote.slot_id, {}).setdefault(
                vote.choice, []
            ).append(who)

        entries = []
        for slot in slots:
            voters = voters_by_slot.get(slot.uuid, {})
            entries.append(
                {
                    "start": slot.start.astimezone(user_tz).strftime("%Y-%m-%d %H:%M"),
                    "end": slot.end.astimezone(user_tz).strftime("%Y-%m-%d %H:%M")
                    if slot.end
                    else "",
                    "yes": slot.yes_count,
                    "maybe": slot.maybe_count,
                    "no": slot.no_count,
                    "voters": voters,
                }
            )

        payload = {
            "title": poll.title,
            "status": poll.status,
            "created_by": poll.created_by.username,
            "invitees": sorted(
                PollInvitee.objects.filter(poll=poll).values_list(
                    "user__username", flat=True
                )
            ),
            "slots": entries,
        }
        # Ranked the same way the UI does: a maybe is worth less than a yes
        # but still beats silence, so it breaks ties instead of being ignored.
        best = max(entries, key=lambda e: (e["yes"], e["maybe"]), default=None)
        if best and (best["yes"] or best["maybe"]):
            payload["leading_slot"] = best["start"]
        if not any(e["yes"] or e["maybe"] or e["no"] for e in entries):
            payload["note"] = "Nobody has voted yet."
        return json.dumps(payload, ensure_ascii=False)
