"""Fetch and sync external ICS calendar feeds."""

import hashlib
import logging

import httpx2
import regex
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from workspace.calendar.models import Event
from workspace.calendar.models_external import ExternalCalendar
from workspace.calendar.services.calendar_objects import (
    object_unchanged,
    save_object,
)
from workspace.calendar.services.ical_objects import (
    dated,
    is_dated,
    read_calendar,
    standalone,
)
from workspace.common.url_guard import (
    ResponseTooLarge,
    UnsafeUrl,
    check_remote_url,
    guarded_transport,
    read_capped,
)
from workspace.users.services.settings import get_user_timezone

logger = logging.getLogger(__name__)

# A feed holding years of a busy calendar stays well under this.
MAX_FEED_BYTES = 20 * 1024 * 1024
MAX_FEED_REDIRECTS = 5

# The lines a server may write anew at each request in an event that did not
# change. Nothing the calendar shows comes from them.
_STAMPS = regex.compile(
    r"^(?:DTSTAMP|CREATED|LAST-MODIFIED)[;:].*$", regex.MULTILINE | regex.IGNORECASE
)


def sync_external_calendar(external_calendar, *, force=False):
    """Fetch an ICS feed and sync its objects into the linked Calendar.

    - Uses ETag/If-None-Match to skip unchanged feeds.
    - Skips one that says the same as the last feed stored: many servers send
      no ETag, and the same events at every poll. *force* goes over them all
      the same.
    - Writes each object - a series and its exceptions, or a single event -
      keyed by UID, and leaves an object the feed did not change untouched.
    - Deletes the objects whose UID is no longer in the feed.

    The feed is fetched and read before the transaction opens: on SQLite a
    transaction holds the write lock of the whole database from its first
    statement, and a slow feed or a long one would keep every other writer
    waiting.
    """
    ics_text = _fetch_feed(external_calendar)
    if ics_text is None:  # 304 Not Modified
        _record_success(external_calendar)
        return

    # Floating (naive) feed times mean "local time of the observer": the
    # closest observer we have is the calendar owner.
    observer_tz = get_user_timezone(external_calendar.calendar.owner)
    digest = _digest(external_calendar, ics_text, observer_tz)
    if digest == external_calendar.last_digest and not force:
        # Unless another run stored a newer feed meanwhile: next to its events,
        # the ETag of this one would turn a "not modified" into a lie.
        ExternalCalendar.objects.filter(
            pk=external_calendar.pk, last_digest=digest
        ).update(
            last_etag=external_calendar.last_etag,
            last_synced_at=timezone.now(),
            last_error="",
        )
        return

    feed = read_calendar(ics_text, observer_tz)
    # What could not be read this time may be the next, from the same text:
    # reading the zones of a feed is bounded in time.
    external_calendar.last_digest = "" if feed.unreadable else digest
    _store_feed(external_calendar, feed)


def _digest(external_calendar, ics_text, observer_tz):
    """What a feed says, short enough to tell the next one is the same.

    With what decides what is stored of it: the calendar it fills, the
    timezone of its floating times and the release, so that an upgrade reads
    every feed again. And the day, which puts right within one whatever else
    came between a feed and its events, an edit in the admin or new timezone
    rules.
    """
    context = (
        external_calendar.calendar_id,
        observer_tz,
        settings.APP_VERSION,
        timezone.localdate(timezone=observer_tz),
    )
    text = "\n".join([*map(str, context), _STAMPS.sub("", ics_text)])
    return hashlib.sha256(text.encode()).hexdigest()


def _record_success(external_calendar, *changed):
    """Save that the feed was synced, with the *changed* columns."""
    external_calendar.last_synced_at = timezone.now()
    external_calendar.last_error = ""
    external_calendar.save(update_fields=["last_synced_at", "last_error", *changed])


@transaction.atomic
def _store_feed(external_calendar, feed):
    # Scheduled polls are serialized by their claim, manual syncs are not: two
    # runs reading the same exceptions would each add the same new one.
    list(
        type(external_calendar)
        .objects.select_for_update()
        .filter(pk=external_calendar.pk)
        .values_list("pk", flat=True)
    )
    calendar = external_calendar.calendar

    # A feed changes a few events at a time: without comparing first, every
    # row would be rewritten (and its ``updated_at`` advanced) with them.
    existing_by_uid = {
        master.ical_uid: master
        for master in Event.objects.filter(
            calendar=calendar, recurrence_parent__isnull=True, ical_uid__isnull=False
        )
        .exclude(ical_uid="")
        .prefetch_related("exceptions")
    }

    # An event the feed lists but that could not be read this time is still
    # in the feed: only the ones that left it are deleted.
    seen_uids = set(feed.unreadable)
    for obj in feed.objects:
        obj = standalone(obj)
        seen_uids.add(obj.uid)
        master = existing_by_uid.get(obj.uid)
        if master is not None and (obj.uid in feed.unreadable or not is_dated(obj)):
            # Rewriting it from what could be read would drop the rest, the
            # exceptions included: keep what is stored until the feed mends.
            continue
        obj = dated(obj)
        if obj is None:
            continue
        organizer = obj.master.organizer
        if master is None:
            _create_object(calendar, obj, organizer)
        elif not object_unchanged(master, obj, external_organizer=organizer):
            save_object(master, obj, external_organizer=organizer)

    # Remove the objects that disappeared from the feed, exceptions included.
    Event.objects.filter(
        calendar=calendar,
        recurrence_parent__isnull=True,
        ical_uid__isnull=False,
    ).exclude(
        ical_uid__in=seen_uids,
    ).exclude(
        ical_uid="",
    ).delete()

    _record_success(external_calendar, "last_etag", "last_digest")


def _create_object(calendar, obj, organizer):
    master = Event(calendar=calendar, owner=calendar.owner, ical_uid=obj.uid)
    try:
        with transaction.atomic():
            save_object(master, obj, external_organizer=organizer)
    except IntegrityError:
        # A concurrent sync of the same feed inserted this UID first (the
        # unique constraint on calendar and UID): write over its row instead.
        master = Event.objects.get(
            calendar=calendar, ical_uid=obj.uid, recurrence_parent__isnull=True
        )
        save_object(master, obj, external_organizer=organizer)


def _fetch_feed(external_calendar):
    """Fetch the ICS feed, returning the text or None on 304.

    The URL is the user's, so the connection only goes to a public address,
    on every redirect hop too, and the body is capped.
    """
    check_remote_url(external_calendar.url)
    headers = {}
    if external_calendar.last_etag:
        headers["If-None-Match"] = external_calendar.last_etag

    with (
        httpx2.Client(
            transport=guarded_transport(),
            timeout=30,
            follow_redirects=True,
            max_redirects=MAX_FEED_REDIRECTS,
        ) as client,
        client.stream("GET", external_calendar.url, headers=headers) as resp,
    ):
        if resp.status_code == 304:
            return None
        resp.raise_for_status()
        body = read_capped(resp, MAX_FEED_BYTES)
        encoding = resp.encoding or "utf-8"

    external_calendar.last_etag = resp.headers.get("ETag", "")
    return body.decode(encoding, errors="replace")


def sync_error_message(exc):
    """What ``last_error`` shows the owner for a failed sync.

    Built from the kind of failure, never from the exception's text: that
    text quotes the remote's answer and the addresses tried, which is what a
    probe of the server's network would read back through the API.
    """
    if isinstance(exc, UnsafeUrl):
        return exc.user_message
    if isinstance(exc, ResponseTooLarge):
        return _("The feed is larger than %(size)d MB.") % {
            "size": exc.max_bytes // (1024 * 1024)
        }
    if isinstance(exc, httpx2.HTTPStatusError):
        return _("The feed server answered with HTTP status %(status)d.") % {
            "status": exc.response.status_code
        }
    if isinstance(exc, httpx2.TooManyRedirects):
        return _("The feed redirects too many times.")
    if isinstance(exc, httpx2.TimeoutException):
        return _("The feed server did not answer in time.")
    if isinstance(exc, httpx2.HTTPError):
        return _("The feed server could not be reached.")
    if isinstance(exc, ValueError):
        return _("The feed is not a valid iCalendar file.")
    return _("Unexpected error, see the server logs.")


def external_calendars_with_errors():
    """Active external calendars whose last sync recorded an error."""
    from workspace.calendar.models_external import ExternalCalendar

    return ExternalCalendar.objects.filter(is_active=True).exclude(last_error="")


def queue_external_calendar_syncs(externals):
    """Queue a background sync for the active feeds in *externals*.

    Returns the number of syncs queued. Manual dispatches carry no claim
    token (see ``calendar.sync_external_calendar``).
    """
    from workspace.calendar.tasks import sync_external_calendar_task

    count = 0
    for ext in externals.filter(is_active=True):
        sync_external_calendar_task.delay(str(ext.uuid))
        count += 1
    return count


def clear_sync_errors(externals):
    """Blank ``last_error`` on *externals*; returns the number of rows updated."""
    return externals.exclude(last_error="").update(last_error="")
