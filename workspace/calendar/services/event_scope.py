"""Scope-aware editing and cancellation of calendar events.

A recurring series is stored as one master row plus materialized exception
rows, so "change this one", "change this one and the following ones" and
"change the whole series" are three different writes. The REST views and the
AI tools both need all three, and re-deriving occurrence splitting on either
side is how the two drift apart, so the whole decision tree lives here.

``scope`` is always explicit: there is no default, because guessing ``all``
turns "skip next Monday" into "delete the weekly meeting".
"""

from datetime import UTC, timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.users.queries import pickable_users

from ..models import Calendar, Event, EventMember
from ..models_external import ExternalCalendar
from .guests import copy_guests, sync_guests
from .notifications import notify_in_languages
from .recurrence_rule import (
    apply_rule,
    continue_after,
    last_before,
    truncate_before,
)
from .timezones import (
    current_timezone_name,
    event_timezone,
    normalize_all_day,
    typed_day_label,
)

User = get_user_model()

# Fields a caller may set directly on an event row.
EDITABLE_FIELDS = (
    "title",
    "description",
    "start",
    "end",
    "all_day",
    "location",
    "recurrence_rule",
)


class EventScopeError(Exception):
    """An edit that cannot be satisfied - bad scope, missing occurrence, no access.

    ``status_code`` is the HTTP status the REST layer should answer with;
    tool callers only read ``detail``.
    """

    def __init__(self, detail, status_code=400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def is_external_calendar(calendar_id):
    """True when the calendar is fed by an ICS subscription.

    Writes to those are pointless: the next ``sync_external_calendar`` run
    reverts them, and the caller has already reported success.
    """
    return ExternalCalendar.objects.filter(calendar_id=calendar_id).exists()


def assert_writable(event, user):
    """Raise unless *user* may write *event*."""
    if event.owner_id != user.id:
        raise EventScopeError(_("Only the owner can edit this event."), 403)
    if is_external_calendar(event.calendar_id):
        raise EventScopeError(
            _("This event comes from an external calendar and cannot be edited."), 403
        )


def names_occurrence(event, original_start):
    """Whether *event* has occurrences to write apart from it.

    One that no longer repeats keeps those changed on their own while it did.
    """
    return event.is_recurring or (
        original_start is not None
        and event.exceptions.filter(original_start=original_start).exists()
    )


def _truncate_series(master, cut):
    """Stop *master* before *cut*, rewriting the rule and its derived bound.

    The rule text is authoritative, so a split has to edit it: moving only the
    derived bound would leave clients importing a series that never ends.
    """
    # The last occurrence kept, not the instant before the cut: that one is on
    # the day of the first occurrence dropped, which the picker would show as
    # the end of the series and write back.
    last = last_before(
        master.recurrence_rule, master.start, cut, event_timezone(master)
    ) or cut - timedelta(seconds=1)
    rule = truncate_before(master.recurrence_rule, last, all_day=master.all_day)
    apply_rule(master, rule)
    master.save(update_fields=["recurrence_rule", "is_recurring", "recurrence_until"])


def _move_target(calendar_id, user):
    """The calendar *user* may move an event into, or raise EventScopeError."""
    try:
        calendar = Calendar.objects.get(pk=calendar_id, owner=user)
    except Calendar.DoesNotExist:
        raise EventScopeError(_("Calendar not found.")) from None
    if is_external_calendar(calendar.pk):
        raise EventScopeError(_("Cannot move events into an external calendar."), 403)
    return calendar


def _apply_fields(event, data, user):
    """Apply common field updates to an event."""
    if event.is_exception:
        # The rule is the series': an occurrence that carried one would be
        # taken for a series of its own, which no listing shows.
        data = {
            name: value for name, value in data.items() if name != "recurrence_rule"
        }
    # apply_rule below always re-derives the recurrence columns.
    changed = {"recurrence_rule", "is_recurring", "recurrence_until", "updated_at"}
    if "calendar_id" in data:
        event.calendar = _move_target(data["calendar_id"], user)
        changed.add("calendar")

    had_recurrence = event.is_recurring
    was_all_day = event.all_day
    for field in EDITABLE_FIELDS:
        if field in data:
            setattr(event, field, data[field])
            changed.add(field)
    if event.all_day:
        # Enforce the storage invariant even when all_day was already set
        # and only start/end changed: a value the caller sent names its day
        # in the zone DRF read it in, a timed one already stored is on the
        # caller's day, and an all-day label already stored stays.
        for field in ("start", "end"):
            value = getattr(event, field)
            if field in data:
                setattr(event, field, typed_day_label(value))
            elif not was_all_day and value is not None:
                setattr(event, field, typed_day_label(timezone.localtime(value)))
        event.timezone = ""
        changed.update(("start", "end", "timezone"))
    elif event.recurrence_rule and not had_recurrence and not event.timezone:
        # Checked against the raw field, not is_recurring: apply_rule (which
        # recomputes is_recurring) runs after this block, so is_recurring
        # still reflects the pre-edit state here. Only a series GAINING
        # recurrence anchors its wall clock in the editing zone. Legacy
        # recurring series (blank timezone) must keep UTC expansion:
        # stamping them on an unrelated edit would shift future occurrences
        # and orphan their exceptions.
        event.timezone = current_timezone_name()
        changed.add("timezone")
    # One call, after every field has settled: the bound is derived from the
    # rule AND from start/end/timezone, any of which the loop above may have
    # moved. The plain setattr in the loop is what this call then normalizes.
    apply_rule(event, event.recurrence_rule)
    # Invitation replies and ICS processing write the same rows: a whole-row
    # save would put back what they wrote since this event was loaded.
    event.save(update_fields=sorted(changed))


@transaction.atomic
def sync_members(event, member_ids, owner_id):
    """Sync event members from a list of user IDs.

    Returns the set of user IDs that were added or removed (already notified
    separately, so the caller must not notify them twice).
    """
    current = set(
        event.members.filter(user__isnull=False).values_list("user_id", flat=True)
    )
    new_ids = set(member_ids) - {owner_id}
    to_remove = current - new_ids
    if to_remove:
        removed_users = list(User.objects.filter(id__in=to_remove))
        EventMember.objects.filter(event=event, user_id__in=to_remove).delete()
        if removed_users:
            notify_in_languages(
                recipients=removed_users,
                message=lambda: (
                    _('Removed from "%(title)s"') % {"title": event.title},
                    _("%(user)s removed you from an event.")
                    % {"user": event.owner.username},
                ),
                url=f"/calendar?event={event.pk}",
                actor=event.owner,
                source=event,
            )
    to_add = new_ids - current
    users = list(pickable_users().filter(id__in=to_add)) if to_add else []
    to_add = {u.id for u in users}
    if users:
        EventMember.objects.bulk_create(
            [EventMember(event=event, user=u) for u in users]
        )
        notify_in_languages(
            recipients=users,
            message=lambda: (
                _('Invited to "%(title)s"') % {"title": event.title},
                _("%(user)s invited you to an event.") % {"user": event.owner.username},
            ),
            url=f"/calendar?event={event.pk}",
            actor=event.owner,
            source=event,
        )
    return to_add | to_remove


def _copy_members(source, target, data, user):
    """Give *target* the members and guests named in *data*, or inherit *source*'s.

    Accounts and external guests are independent: a payload naming only one
    of the two lists still inherits the other.
    """
    if "guests" in data:
        sync_guests(target, data["guests"])
    else:
        copy_guests(source, target)

    if "member_ids" not in data:
        EventMember.objects.bulk_create(
            [
                EventMember(event=target, user=m.user, status=m.status)
                for m in source.members.filter(user__isnull=False)
            ]
        )
        return

    member_ids = set(data["member_ids"]) - {user.id}
    existing_ids = set(
        source.members.filter(user__isnull=False).values_list("user_id", flat=True)
    )
    kept_users = list(User.objects.filter(id__in=member_ids & existing_ids))
    new_users = list(pickable_users().filter(id__in=member_ids - existing_ids))
    EventMember.objects.bulk_create(
        [EventMember(event=target, user=u) for u in kept_users + new_users]
    )
    if new_users:
        notify_in_languages(
            recipients=new_users,
            message=lambda: (
                _('Invited to "%(title)s"') % {"title": target.title},
                _("%(user)s invited you to an event.") % {"user": user.username},
            ),
            url=f"/calendar?event={target.pk}",
            actor=user,
            source=target,
        )


def _inherited_end(master, start):
    """End of an occurrence starting at *start*, keeping the series' duration.

    Anchoring on *start* rather than on the occurrence's original slot is what
    keeps a moved occurrence coherent: a caller that passes a new start and no
    end would otherwise get the old slot's end, i.e. an event that finishes
    before it begins.
    """
    if not master.end:
        return None
    return start + (master.end - master.start)


def _derived_times(master, data, original_start):
    """Return ``(start, end, all_day)`` for a row split off *master*.

    The all-day invariant is enforced here for the same reason
    ``_apply_fields`` enforces it on the update path: ``all_day`` can be
    inherited from the master while ``start`` comes from the caller, so a
    payload that never mentions ``all_day`` can still land a non-midnight
    day label that the rest of the module assumes cannot exist.
    """
    all_day = data.get("all_day", master.all_day)
    if not all_day:
        start = data.get("start", original_start)
        return start, data.get("end", _inherited_end(master, start)), False
    # The caller's values name their day as typed; the slot of an all-day
    # series is a label, read back in the caller's zone, and the slot of a
    # timed one is on the caller's day.
    if "start" in data:
        start = typed_day_label(data["start"])
    elif master.all_day:
        start = normalize_all_day(original_start)
    else:
        start = typed_day_label(timezone.localtime(original_start))
    if "end" in data:
        end = typed_day_label(data["end"])
    else:
        end = normalize_all_day(_inherited_end(master, start))
    return start, end, True


def _data_for_series(series, data, original_start):
    """*data*, written about the occurrence at *original_start*, as the edit
    it makes to the whole *series*.

    The dates of an edit are those of the occurrence the caller had in front
    of them. The series starts earlier: it takes how far that occurrence was
    moved, never its dates, or every occurrence before it would be gone. The
    move is measured on the clock the series repeats on, so that one hour
    later stays one hour later on the other side of a clock change.
    """
    if "start" not in data and "end" not in data:
        return data
    all_day = data.get("all_day", series.all_day)
    zone = UTC if all_day else event_timezone(series) or UTC

    def times_of(start, end, was_all_day):
        if all_day and not was_all_day:
            return tuple(
                typed_day_label(timezone.localtime(value)) if value else None
                for value in (start, end)
            )
        return start, end

    def wall_clock(value):
        return value.astimezone(zone).replace(tzinfo=None)

    # The slot arrives on the caller's clock, where the label of an all-day
    # occurrence reads as the day before west of UTC.
    slot = original_start.astimezone(UTC)
    changed = series.exceptions.filter(original_start=slot, is_cancelled=False).first()
    if changed is not None:
        shown = times_of(changed.start, changed.end, changed.all_day)
    else:
        shown = times_of(slot, _inherited_end(series, slot), series.all_day)
    shown_start, shown_end = shown
    first_start, first_end = times_of(series.start, series.end, series.all_day)

    typed_start = data.get("start", shown_start)
    typed_end = data.get("end")
    if all_day:
        typed_start = typed_day_label(typed_start)
        typed_end = typed_day_label(typed_end)

    start = first_start
    moved = wall_clock(typed_start) - wall_clock(shown_start)
    if moved:
        start = (wall_clock(first_start) + moved).replace(tzinfo=zone).astimezone(UTC)

    # The series keeps its own duration unless the caller gave another one:
    # an occurrence changed on its own may last longer than the others.
    duration = first_end - first_start if first_end else None
    if "end" in data:
        typed_duration = typed_end - typed_start if typed_end else None
        shown_duration = shown_end - shown_start if shown_end else None
        if typed_duration != shown_duration:
            duration = typed_duration
    end = start + duration if duration is not None else None

    rest = {name: value for name, value in data.items() if name not in ("start", "end")}
    if (start, end) == (first_start, first_end):
        return rest
    return {**rest, "start": start, "end": end}


def _require_original_start(original_start, scope):
    if not original_start:
        raise EventScopeError(f"original_start is required for scope={scope}.")


@transaction.atomic
def update_event(event, data, user, *, scope, original_start=None):
    """Apply *data* to *event* under *scope*, and return the row that was written.

    That row is the event itself for ``all``, the materialized exception for
    ``this``, and the newly split master for ``future`` - never the same
    object for two different scopes, which is why callers re-read it rather
    than assuming they still hold the target.

    With *original_start*, the dates in *data* are those of that occurrence,
    under ``all`` too: the series is moved as far as the occurrence was.
    Without it they are those of the series itself.
    """
    if not names_occurrence(event, original_start):
        return _update_whole_event(event, data, user)
    if scope == "all":
        if original_start is not None:
            data = _data_for_series(event, data, original_start)
        return _update_whole_event(event, data, user)
    if scope == "this":
        return _update_single_occurrence(event, data, user, original_start)
    if scope == "future":
        return _update_future_occurrences(event, data, user, original_start)
    raise EventScopeError("Invalid scope.")


def _update_whole_event(event, data, user):
    _apply_fields(event, data, user)

    changed_ids = set()
    if "member_ids" in data:
        changed_ids = sync_members(event, data["member_ids"], user.id)
    if "guests" in data:
        sync_guests(event, data["guests"])

    # Notify remaining members about the update, excluding the editor and
    # the users sync_members already told about their add/removal.
    exclude_ids = changed_ids | {user.id}
    member_users = list(
        User.objects.filter(calendar_invitations__event=event).exclude(
            id__in=exclude_ids
        )
    )
    if member_users:
        notify_in_languages(
            recipients=member_users,
            message=lambda: (
                _('"%(title)s" was updated') % {"title": event.title},
                _("%(user)s updated an event you are part of.")
                % {"user": user.username},
            ),
            url=f"/calendar?event={event.pk}",
            actor=user,
            source=event,
        )
    return event


def _update_single_occurrence(master, data, user, original_start):
    """Materialize (or update) the exception row for one occurrence."""
    _require_original_start(original_start, "this")

    exc = Event.objects.filter(
        recurrence_parent=master, original_start=original_start
    ).first()
    if exc:
        _apply_fields(exc, data, user)
        if "member_ids" in data:
            sync_members(exc, data["member_ids"], user.id)
        if "guests" in data:
            sync_guests(exc, data["guests"])
        return exc

    start, end, all_day = _derived_times(master, data, original_start)
    with transaction.atomic():
        exc = Event.objects.create(
            calendar=master.calendar,
            title=data.get("title", master.title),
            description=data.get("description", master.description),
            start=start,
            end=end,
            all_day=all_day,
            location=data.get("location", master.location),
            owner=master.owner,
            recurrence_parent=master,
            original_start=original_start,
        )
        _copy_members(master, exc, data, user)
    return exc


@transaction.atomic
def _update_future_occurrences(master, data, user, original_start):
    """Split the series: truncate the old master, start a new one at *original_start*."""
    _require_original_start(original_start, "future")

    # Captured before truncation: the new master continues the series past
    # the split, so it must inherit the rule as it stood before the OLD
    # master got its UNTIL rewritten, not the now-truncated text.
    original_rule = master.recurrence_rule

    _truncate_series(master, original_start)

    Event.objects.filter(
        recurrence_parent=master, original_start__gte=original_start
    ).delete()

    start, end, all_day = _derived_times(master, data, original_start)
    new_master = Event(
        calendar=master.calendar,
        title=data.get("title", master.title),
        description=data.get("description", master.description),
        start=start,
        end=end,
        all_day=all_day,
        location=data.get("location", master.location),
        owner=master.owner,
        # Without the series' zone the split half falls back to legacy
        # fixed-step UTC expansion, shifting every later occurrence by an
        # hour across a DST boundary.
        timezone="" if all_day else master.timezone,
    )
    # The continuation inherits the pre-truncation rule, re-bounded so a COUNT
    # counts what is left rather than starting over from the split point.
    inherited = continue_after(
        original_rule, master.start, original_start, event_timezone(master)
    )
    apply_rule(new_master, data.get("recurrence_rule", inherited))
    new_master.save()

    if "calendar_id" in data:
        try:
            new_master.calendar = _move_target(data["calendar_id"], user)
            new_master.save(update_fields=["calendar_id"])
        except EventScopeError:
            # A calendar the event cannot move into: keep the master's
            # calendar instead of failing the split.
            pass

    _copy_members(master, new_master, data, user)
    return new_master


@transaction.atomic
def cancel_event(event, user, *, scope, original_start=None):
    """Delete or cancel *event* under *scope*.

    ``all`` deletes the row (and its exceptions, by cascade), ``this``
    materializes a cancelled exception so the occurrence disappears from the
    expansion, and ``future`` truncates the series just before
    *original_start*.
    """
    if scope == "all" or not names_occurrence(event, original_start):
        member_users = list(
            User.objects.filter(calendar_invitations__event=event).exclude(id=user.id)
        )
        if member_users:
            notify_in_languages(
                recipients=member_users,
                message=lambda: (
                    _('"%(title)s" was cancelled') % {"title": event.title},
                    _("%(user)s cancelled an event you were part of.")
                    % {"user": user.username},
                ),
                actor=user,
            )
        event.delete()
        return

    if scope not in ("this", "future"):
        raise EventScopeError("Invalid scope.")

    _require_original_start(original_start, scope)

    if scope == "this":
        exc = Event.objects.filter(
            recurrence_parent=event, original_start=original_start
        ).first()
        if exc:
            exc.is_cancelled = True
            exc.save(update_fields=["is_cancelled"])
        else:
            Event.objects.create(
                calendar=event.calendar,
                title=event.title,
                start=original_start,
                owner=event.owner,
                recurrence_parent=event,
                original_start=original_start,
                is_cancelled=True,
            )
        return

    _truncate_series(event, original_start)
    Event.objects.filter(
        recurrence_parent=event, original_start__gte=original_start
    ).delete()
