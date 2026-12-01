"""Answering an event invitation.

Answering is not a local state flip: when the event came in as an ICS
invitation, the reply leaves the workspace as an iTIP REPLY mail to the
organiser. Both the REST view and the AI tool go through here so the mail
and the notification always follow the status write.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from workspace.users.services.settings import get_user_language

from ..models import Event, EventMember

logger = logging.getLogger(__name__)

# A reply still owed this long after the answer never reached the broker, or
# its delivery was lost: the sweep queues it again.
REPLY_RETRY_AFTER = timedelta(minutes=10)
# Past this the organiser has moved on, or the mail account cannot send.
REPLY_GIVE_UP_AFTER = timedelta(days=1)


class NotInvitedError(Exception):
    """The user has no membership row on the event."""


def _response_title(status):
    """The organiser's notification title for an answer, in the active language."""
    if status == EventMember.Status.ACCEPTED:
        return _('%(user)s accepted "%(title)s"')
    if status == EventMember.Status.DECLINED:
        return _('%(user)s declined "%(title)s"')
    return _('%(user)s answered "%(title)s"')


def withdraw_response(event_id, user):
    """Take back *user*'s answer to the invitation: it is pending again.

    Nothing leaves the workspace: a reply already mailed to an outside
    organiser stands until the next answer replaces it.
    """
    membership = EventMember.objects.filter(event_id=event_id, user=user).first()
    if not membership:
        raise NotInvitedError
    membership.status = EventMember.Status.PENDING
    membership.reply_pending_since = None
    membership.save(update_fields=["status", "reply_pending_since"])
    return membership


@transaction.atomic
def respond_to_invitation(event_id, user, status):
    """Record *user*'s answer to the invitation and fan out the consequences.

    Returns the ``(EventMember, Event)`` pair. Raises :class:`NotInvitedError`
    when the user was never invited.
    """
    from workspace.notifications.services.notifications import notify

    membership = EventMember.objects.filter(event_id=event_id, user=user).first()
    if not membership:
        raise NotInvitedError

    event = Event.objects.select_related("owner", "calendar").get(pk=event_id)
    owes_reply = bool(event.external_organizer and event.source_message_id)
    membership.status = status
    answered_at = timezone.now()
    membership.reply_pending_since = answered_at if owes_reply else None
    membership.save(update_fields=["status", "reply_pending_since"])

    if event.owner_id != user.id:
        with translation.override(get_user_language(event.owner)):
            notify(
                recipient=event.owner,
                origin="calendar",
                title=_response_title(membership.status)
                % {"user": user.username, "title": event.title},
                url=f"/calendar?event={event.pk}",
                actor=user,
                source=event,
            )

    if owes_reply:
        from workspace.calendar.tasks import send_ics_reply

        answer = membership.status
        # A broker outage does not fail the answer: the reply is stored as
        # owed, and resend_pending_replies queues it again.
        transaction.on_commit(
            lambda: send_ics_reply.delay(
                str(event.pk), user.id, answer, answered_at.isoformat()
            ),
            robust=True,
        )
    return membership, event


def owed_reply(event_id, user_id, status, answered_at):
    """Whether the reply of the answer *status* given at *answered_at* is still
    owed: an answer given since owes its own, and only that one is sent."""
    return EventMember.objects.filter(
        event_id=event_id,
        user_id=user_id,
        status=status,
        reply_pending_since=answered_at,
    ).exists()


def mark_reply_sent(event_id, user_id, answered_at):
    """Clear the reply owed for the answer given at *answered_at*, once mailed.

    An answer given since keeps its own reply owed.
    """
    EventMember.objects.filter(
        event_id=event_id, user_id=user_id, reply_pending_since=answered_at
    ).update(reply_pending_since=None)


def resend_pending_replies():
    """Queue again the replies owed for a while; returns how many.

    A reply owed for too long is dropped, so a mail account that cannot send
    is not retried forever.
    """
    from workspace.calendar.tasks import send_ics_reply

    now = timezone.now()
    dropped = EventMember.objects.filter(
        reply_pending_since__lt=now - REPLY_GIVE_UP_AFTER
    ).update(reply_pending_since=None)
    if dropped:
        logger.warning("Gave up sending %d invitation replies", dropped)

    owed = EventMember.objects.filter(
        reply_pending_since__lt=now - REPLY_RETRY_AFTER,
        status__in=[EventMember.Status.ACCEPTED, EventMember.Status.DECLINED],
        user__isnull=False,
    ).values_list("event_id", "user_id", "status", "reply_pending_since")
    resent = 0
    for event_id, user_id, status, answered_at in owed:
        send_ics_reply.delay(str(event_id), user_id, status, answered_at.isoformat())
        resent += 1
    return resent
