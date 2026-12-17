"""Marking what a person has read."""

from django.db import transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from workspace.core.events import emit

from ..events import ConversationRead
from ..models import Conversation, ConversationMember
from .threads import (
    mark_conversation_threads_read,
    mark_thread_read,
    mark_threads_read_in,
)


@transaction.atomic
def mark_conversation_read(membership):
    """Everything in the conversation of *membership* is read by its member."""
    from workspace.notifications.services.notifications import mark_source_read

    # The badge zeroed below counts thread replies too (for participants), so
    # the per-thread counters must fall with it - otherwise opening an old
    # thread later subtracts its stale backlog from a badge that no longer
    # contains it. Unconditional: a stale thread counter can outlive an
    # already-zero badge. First, in the order a reply takes the same rows
    # (posting._thread_delivery): the other way round, the two deadlock on
    # PostgreSQL.
    mark_conversation_threads_read([membership.user_id], membership.conversation_id)

    # Decided by the database, not by *membership*: it was read before this
    # transaction, and a message counted since must be cleared too.
    now = timezone.now()
    caught_up = (
        ConversationMember.objects.filter(pk=membership.pk)
        .filter(Q(unread_count__gt=0) | Q(last_read_at__isnull=True))
        .update(last_read_at=now, unread_count=0)
    )
    if caught_up:
        membership.last_read_at = now
        membership.unread_count = 0

    # Clear this conversation's unread notification (cache + SSE included).
    conversation = Conversation(pk=membership.conversation_id)
    mark_source_read(membership.user, conversation)
    # Opening a conversation already read moves no receipt: nothing to tell.
    if caught_up:
        emit(ConversationRead, conversation, actor=membership.user)


@transaction.atomic
def mark_all_conversations_read(user):
    """``mark_conversation_read`` for every conversation *user* is in.
    Returns how many it caught up."""
    from workspace.notifications.services.notifications import mark_sources_read

    memberships = ConversationMember.objects.filter(user=user, left_at__isnull=True)
    conversation_ids = list(memberships.values_list("conversation_id", flat=True))
    # Thread counters before badges, as in mark_conversation_read. Their rows
    # stay locked until commit, so a reply cannot land between the two.
    mark_threads_read_in(user.pk, conversation_ids)
    behind = memberships.filter(Q(unread_count__gt=0) | Q(last_read_at__isnull=True))
    caught_up = list(behind.values_list("conversation_id", flat=True))
    if caught_up:
        # Through *behind* again: a conversation another tab caught up in
        # between is left as that tab wrote it.
        behind.filter(conversation_id__in=caught_up).update(
            last_read_at=timezone.now(), unread_count=0
        )
    mark_sources_read(user, [Conversation(pk=pk) for pk in conversation_ids])
    for pk in caught_up:
        emit(ConversationRead, Conversation(pk=pk), actor=user)
    return len(caught_up)


@transaction.atomic
def read_thread(root, user):
    """*user* has read the thread hanging from *root*.

    One transaction: the thread counter and the conversation badge are two
    halves of the same number, so a crash between them would leave the badge
    counting replies the thread no longer has.
    """
    from workspace.notifications.services.notifications import mark_source_read

    cleared = mark_thread_read(root, user)
    # Locked before its badge is read, after the participant row as a reply
    # takes them: a message posted meanwhile waits for this read to commit,
    # so the notification it brings is not read along with the thread.
    membership = (
        ConversationMember.objects.select_for_update()
        .filter(conversation_id=root.conversation_id, user=user)
        .first()
    )
    unread = membership.unread_count if membership else 0
    if cleared:
        # Greatest, not a plain subtraction: the conversation badge is
        # denormalised and must never be pushed below zero by a thread whose
        # counter drifted.
        ConversationMember.objects.filter(
            conversation_id=root.conversation_id, user=user
        ).update(unread_count=Greatest(F("unread_count") - cleared, Value(0)))
        unread = max(0, unread - cleared)
    # The conversation's notification stands for what is unread in it: once
    # this thread was all there was, it is read too, or the push deferred
    # while its reader was active would still ring their phone.
    if not unread:
        mark_source_read(user, Conversation(pk=root.conversation_id))
    return cleared
