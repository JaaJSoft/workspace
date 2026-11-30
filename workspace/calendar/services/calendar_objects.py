"""Calendar objects in the database: find, list, store and delete them.

A calendar object is a series master (or single event) plus its exception
rows. ``ical_objects`` turns one into text and back; this module maps the
parsed form onto rows.
"""

from django.db import transaction
from django.db.models import Q

from workspace.common.uuids import parse_uuid_or_none

from ..models import Event
from .ical_objects import InvalidObject, object_uid
from .recurrence_rule import apply_rule

_EVENT_COLUMNS = [
    "title",
    "description",
    "location",
    "start",
    "end",
    "all_day",
    "timezone",
    "ical_sequence",
    "is_cancelled",
    "ical_extra",
    "recurrence_rule",
    "is_recurring",
    "recurrence_until",
    "updated_at",
]


def calendar_masters(calendar):
    """The series masters and single events of *calendar*, exceptions prefetched."""
    return (
        Event.objects.filter(calendar=calendar, recurrence_parent__isnull=True)
        .prefetch_related("exceptions")
        .order_by("start", "uuid")
    )


def masters_in_range(masters, range_start=None, range_end=None):
    """Narrow *masters* to the objects with an occurrence in the window.

    A loose test, as RFC 4791 9.9 allows: a series is kept while its derived
    bound has not passed, even if no single occurrence lands in the window.
    """
    if range_end is not None:
        masters = masters.filter(start__lt=range_end)
    if range_start is not None:
        masters = masters.filter(
            Q(is_recurring=True, recurrence_until__isnull=True)
            | Q(is_recurring=True, recurrence_until__gte=range_start)
            | Q(is_recurring=False, end__gt=range_start)
            | Q(is_recurring=False, end__isnull=True, start__gte=range_start)
        )
    return masters


def _served_as(masters, names):
    """``{name: master}`` for each of *names* one of *masters* is served as.

    A master is served under its ``dav_name``, or as ``<uuid>.ics`` when it
    has none.
    """
    names = {name for name in names if name}
    uuids = {
        name: parse_uuid_or_none(name.removesuffix(".ics"))
        for name in names
        if name.endswith(".ics")
    }
    named, unnamed = {}, {}
    for master in masters.filter(
        Q(dav_name__in=names)
        | Q(dav_name="", uuid__in=[uuid for uuid in uuids.values() if uuid])
    ):
        if master.dav_name:
            named[master.dav_name] = master
        else:
            unnamed[master.uuid] = master
    found = {}
    for name in names:
        master = named.get(name) or unnamed.get(uuids.get(name))
        if master is not None:
            found[name] = master
    return found


def find_object(calendar, name):
    """The master served as *name* in *calendar*, or None."""
    masters = Event.objects.filter(calendar=calendar, recurrence_parent__isnull=True)
    return _served_as(masters, [name]).get(name)


def find_objects(calendar, names):
    """``{name: master}`` for the *names* served in *calendar*, exceptions
    prefetched."""
    return _served_as(calendar_masters(calendar), names)


@transaction.atomic
def store_object(calendar, name, parsed, existing=None):
    """Write *parsed* as the object *name* of *calendar*; return its master.

    *existing* is the master currently served under *name*, None for a create.
    """
    if existing is not None and object_uid(existing) != parsed.uid:
        raise InvalidObject("An object's UID cannot change.", "no-uid-conflict")
    clash = Event.objects.filter(calendar=calendar, ical_uid=parsed.uid)
    if existing is not None:
        clash = clash.exclude(pk=existing.pk)
    if clash.exists():
        raise InvalidObject("Another object already has this UID.", "no-uid-conflict")

    if existing is None:
        master = Event(
            calendar=calendar,
            owner=calendar.owner,
            dav_name=name,
            ical_uid=parsed.uid,
            source=Event.Source.CALDAV,
        )
    else:
        master = existing
    save_object(master, parsed, exception_source=Event.Source.CALDAV)
    return master


def save_object(master, parsed, exception_source=None, **fields):
    """Write *parsed* onto *master* and its exception rows.

    *master* is a saved row or a new one. Exceptions are replaced as a set: an
    occurrence override the object no longer holds is an edit undone. *fields*
    are further master columns the caller owns (the organizer of a feed event,
    the message an invitation came in).
    """
    _apply(master, parsed.master, parsed.master.rule)
    for name, value in fields.items():
        setattr(master, name, value)
    created = master._state.adding
    if created:
        master.save()
    else:
        master.save(update_fields=[*_EVENT_COLUMNS, *fields])

    current = (
        {} if created else {exc.original_start: exc for exc in master.exceptions.all()}
    )
    for override in parsed.overrides:
        save_occurrence(
            master,
            override,
            current.pop(override.recurrence_id, None),
            exception_source,
        )
    if current:
        Event.objects.filter(pk__in=[exc.pk for exc in current.values()]).delete()


def save_occurrence(master, override, existing=None, source=None):
    """Write the occurrence *override* of *master*: *existing*, or a new row."""
    exc = existing or Event(
        calendar=master.calendar,
        owner=master.owner,
        recurrence_parent=master,
        original_start=override.recurrence_id,
        source=source or master.source,
    )
    _apply(exc, override, "")
    if exc._state.adding:
        exc.save()
    else:
        exc.save(update_fields=_EVENT_COLUMNS)
    return exc


def object_unchanged(master, parsed, **fields):
    """Whether saving *parsed* (and *fields*) would leave *master* as it is.

    Reads ``master.exceptions``, so prefetch them when checking many objects.
    """
    expected = {**_columns(parsed.master, parsed.master.rule), **fields}
    if any(getattr(master, name) != value for name, value in expected.items()):
        return False
    current = {exc.original_start: exc for exc in master.exceptions.all()}
    if current.keys() != {override.recurrence_id for override in parsed.overrides}:
        return False
    return all(
        getattr(current[override.recurrence_id], name) == value
        for override in parsed.overrides
        for name, value in _columns(override, "").items()
    )


def _columns(parsed, rule):
    return {
        "title": parsed.title,
        "description": parsed.description,
        "location": parsed.location,
        "start": parsed.start,
        "end": parsed.end,
        "all_day": parsed.all_day,
        "timezone": parsed.timezone,
        "ical_sequence": parsed.sequence,
        "is_cancelled": parsed.cancelled,
        "ical_extra": parsed.extra,
        "recurrence_rule": rule,
    }


def _apply(event, parsed, rule):
    columns = _columns(parsed, rule)
    rule = columns.pop("recurrence_rule")
    for name, value in columns.items():
        setattr(event, name, value)
    apply_rule(event, rule)
