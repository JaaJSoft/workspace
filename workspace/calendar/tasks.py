import logging
from datetime import datetime, timedelta

from celery import shared_task

from workspace.common.celery_claim import cas_finalize, dispatch_due
from workspace.common.logging import scrub
from workspace.common.task_priority import LOW_PRIORITY, NORMAL_PRIORITY

logger = logging.getLogger(__name__)


@shared_task(
    name="calendar.send_ics_reply",
    priority=NORMAL_PRIORITY,
    ignore_result=True,
    soft_time_limit=30,
)
def send_ics_reply(event_id, user_id, response_status, answered_at):
    """Send an iCalendar REPLY email to the event organizer.

    *answered_at* (ISO 8601) tells this answer from one given since: it is the
    reply's DTSTAMP, which the organizer orders replies by.
    """
    import email.policy
    from email.message import EmailMessage, MIMEPart
    from email.utils import formataddr, formatdate, make_msgid

    from django.contrib.auth import get_user_model
    from django.utils import translation
    from django.utils.translation import gettext as _

    from workspace.calendar.models import Event, EventMember
    from workspace.calendar.services.ics_builder import build_reply
    from workspace.calendar.services.invitations import mark_reply_sent, owed_reply
    from workspace.mail.services.smtp import connect_smtp, hang_up
    from workspace.users.services.settings import get_user_language

    User = get_user_model()
    answered_at = datetime.fromisoformat(answered_at)

    try:
        event = Event.objects.select_related("calendar__mail_account").get(pk=event_id)
    except Event.DoesNotExist:
        return

    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return
    if not user.is_active:
        mark_reply_sent(event_id, user_id, answered_at)
        return
    if not owed_reply(event_id, user_id, response_status, answered_at):
        return

    account = event.calendar.mail_account
    if not account:
        # Nothing to send it from: it would stay owed forever.
        mark_reply_sent(event_id, user_id, answered_at)
        return

    ics_data = build_reply(event, user, response_status, answered_at)
    name = user.get_full_name() or user.username
    values = {"name": name, "title": event.title}

    # The organizer is outside the workspace: the reply is written in the
    # language of the member who answered.
    with translation.override(get_user_language(user)):
        if response_status == EventMember.Status.ACCEPTED:
            subject = _("Accepted: %(title)s") % values
            body = _('%(name)s has accepted "%(title)s".') % values
        else:
            subject = _("Declined: %(title)s") % values
            body = _('%(name)s has declined "%(title)s".') % values

    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = formataddr((name, account.email))
    msg["To"] = event.external_organizer
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=account.email.split("@")[-1])
    msg.set_content(body)
    msg.make_mixed()

    calendar_part = MIMEPart(policy=email.policy.SMTP)
    calendar_part.set_content(
        ics_data.decode("utf-8"), subtype="calendar", params={"method": "REPLY"}
    )
    msg.attach(calendar_part)

    server = connect_smtp(account)
    try:
        server.sendmail(account.email, [event.external_organizer], msg.as_bytes())
    finally:
        hang_up(server)
    mark_reply_sent(event_id, user_id, answered_at)


@shared_task(
    name="calendar.resend_pending_replies",
    priority=LOW_PRIORITY,
    ignore_result=True,
)
def resend_pending_replies():
    """Queue again the invitation replies the broker never delivered."""
    from workspace.calendar.services.invitations import (
        resend_pending_replies as resend_owed,
    )

    resent = resend_owed()
    if resent:
        logger.info("Queued %d invitation replies again", resent)
    return resent


@shared_task(
    name="calendar.sync_external_calendar",
    priority=LOW_PRIORITY,
    ignore_result=True,
    soft_time_limit=120,
)
def sync_external_calendar_task(external_calendar_uuid, claim_token=None):
    """Sync a single external ICS calendar feed.

    ``claim_token`` is the value the dispatcher CAS-wrote into
    ``last_synced_at``. The worker finalises its claim by CAS-pinning
    that exact value (see :func:`workspace.common.celery_claim.cas_finalize`)
    so a duplicate Celery delivery whose row was already finalised by
    the winning worker matches zero rows and bails before re-fetching
    the feed. Calls without a token (manual ``sync`` button, direct
    test calls) skip the CAS.
    """
    from django.utils import timezone, translation

    from workspace.calendar.models_external import ExternalCalendar
    from workspace.calendar.services.ics_sync import (
        sync_error_message,
        sync_external_calendar,
    )
    from workspace.users.services.settings import get_user_language

    try:
        ext = ExternalCalendar.objects.select_related("calendar").get(
            uuid=external_calendar_uuid,
        )
    except ExternalCalendar.DoesNotExist:
        return

    if claim_token and not cas_finalize(
        ExternalCalendar,
        ext.pk,
        claim_field="last_synced_at",
        claim_token=claim_token,
        updates={"last_synced_at": timezone.now()},
        extra_where={"is_active": True},
    ):
        logger.info(
            "External calendar sync skipped (claimed by another worker): ext=%s",
            scrub(str(ext.pk)),
        )
        return
    if claim_token:
        ext.refresh_from_db(fields=["last_synced_at"])

    try:
        # Asked for by hand: go over the events even if the feed is the same.
        sync_external_calendar(ext, force=claim_token is None)
    except Exception as exc:
        with translation.override(get_user_language(ext.calendar.owner)):
            ext.last_error = sync_error_message(exc)
        ext.save(update_fields=["last_error"])
        raise


@shared_task(
    name="calendar.sync_all_external_calendars",
    priority=LOW_PRIORITY,
    ignore_result=True,
)
def sync_all_external_calendars():
    """Dispatch sync tasks for active external calendars due for sync.

    The claim-and-enqueue loop lives in
    :func:`workspace.common.celery_claim.dispatch_due`; what stays here is
    the definition of "due", which is the only part specific to this model.

    Filters on ``last_synced_at`` so the ``(is_active, last_synced_at)``
    composite index is used end-to-end. The 900s threshold matches the
    typical celery-beat cadence; ``last_synced_at IS NULL`` covers
    calendars never synced before
    (note that the dispatcher's claim - a future timestamp - also flips
    such rows out of the IS NULL state, which is what we want).
    """
    from django.db.models import Q
    from django.utils import timezone

    from workspace.calendar.models_external import ExternalCalendar

    threshold = timezone.now() - timedelta(seconds=900)
    due = ExternalCalendar.objects.filter(
        Q(last_synced_at__lt=threshold) | Q(last_synced_at__isnull=True),
        is_active=True,
    ).only("pk", "last_synced_at")
    return dispatch_due(
        due,
        sync_external_calendar_task,
        claim_field="last_synced_at",
        extra_where={"is_active": True},
        label="external calendar sync",
        log=logger,
    ).as_dict()


# Local hour at which each user hears about their day. The cron runs hourly
# and picks, on each run, the users whose wall clock is in that hour.
TODAY_EVENTS_HOUR = 7


@shared_task(
    name="calendar.notify_today_events", priority=NORMAL_PRIORITY, ignore_result=True
)
def notify_today_events():
    """Notify each user of their remaining events today, in their morning.

    Runs hourly: a run handles the users whose local time is in
    ``TODAY_EVENTS_HOUR``, so everyone is notified once a day at the same
    wall-clock hour and about their own local day, whatever their zone.
    Keyed per event through ``notify_stream`` (a recurring occurrence keys
    on its master row), so a rerun merges into the existing unread
    notification instead of stacking a duplicate. Priority "low": the badge
    and the bell are the point - a push per calendar entry every morning
    would be noise. Deleting an event CASCADEs its rows away; displaying it
    in the calendar or the event detail marks them read.
    """
    from django.contrib.auth import get_user_model
    from django.utils import timezone as dj_timezone
    from django.utils import translation
    from django.utils.translation import gettext as _

    from workspace.calendar.upcoming import VirtualOccurrence, get_upcoming_for_user
    from workspace.common.datetimes import format_clock
    from workspace.notifications.services.notifications import notify_stream
    from workspace.users.services.settings import (
        get_user_languages,
        get_user_time_formats,
        get_user_timezones,
    )

    now = dj_timezone.now()
    users = list(get_user_model().objects.filter(is_active=True).only("pk"))
    zones = get_user_timezones([user.pk for user in users])
    users = [u for u in users if now.astimezone(zones[u.pk]).hour == TODAY_EVENTS_HOUR]
    languages = get_user_languages([user.pk for user in users])
    time_formats = get_user_time_formats([user.pk for user in users])
    notified = 0
    for user in users:
        tz = zones[user.pk]
        for event in get_upcoming_for_user(user, now, tz):
            source = event.master if isinstance(event, VirtualOccurrence) else event
            with translation.override(languages[user.pk]):
                if event.all_day:
                    body = _("All day today")
                else:
                    body = _("Today at %(time)s") % {
                        "time": format_clock(
                            event.start.astimezone(tz), time_formats[user.pk]
                        )
                    }
            url = ""
            if not isinstance(event, VirtualOccurrence):
                url = f"/calendar?event={event.uuid}"
            notify_stream(
                recipient_ids=[user.pk],
                source=source,
                origin="calendar",
                title=event.title,
                body=body,
                url=url,
                default_priority="low",
                stream="reminder",
            )
            notified += 1
    if notified:
        logger.info("Today's-event notifications refreshed for %d events", notified)
    return notified
