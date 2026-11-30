"""Marking what a person has read."""

from django.db import transaction
from django.db.models import F, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from ..models import Conversation, ConversationMember
from .notifications import notify_conversation_members
from .threads import mark_conversation_threads_read, mark_thread_read


@transaction.atomic
def mark_conversation_read(membership):
    """Everything in the conversation of *membership* is read by its member."""
    from workspace.notifications.services.notifications import mark_source_read

    if membership.unread_count > 0 or membership.last_read_at is None:
        membership.last_read_at = timezone.now()
        membership.unread_count = 0
        membership.save(update_fields=["last_read_at", "unread_count"])

    # The badge this just zeroed counted thread replies too (for
    # participants), so the per-thread counters must fall with it -
    # otherwise opening an old thread later subtracts its stale backlog
    # from a badge that no longer contains it. Unconditional: a stale
    # thread counter can outlive an already-zero badge.
    mark_conversation_threads_read([membership.user_id], membership.conversation_id)

    # Clear this conversation's unread notification (cache + SSE included).
    conversation = Conversation(pk=membership.conversation_id)
    mark_source_read(membership.user, conversation)
    notify_conversation_members(conversation, exclude_user=membership.user)


@transaction.atomic
def read_thread(root, user):
    """*user* has read the thread hanging from *root*.

    One transaction: the thread counter and the conversation badge are two
    halves of the same number, so a crash between them would leave the badge
    counting replies the thread no longer has.
    """
    cleared = mark_thread_read(root, user)
    if cleared:
        # Greatest, not a plain subtraction: the conversation badge is
        # denormalised and must never be pushed below zero by a thread whose
        # counter drifted.
        ConversationMember.objects.filter(
            conversation_id=root.conversation_id, user=user
        ).update(unread_count=Greatest(F("unread_count") - cleared, Value(0)))
    return cleared
