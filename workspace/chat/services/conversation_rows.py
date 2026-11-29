"""The conversations a person reads, as the API answers them: each one with
its members, its groups and what is the reader's own (unread count, pin, last
message)."""

from django.db.models import OuterRef, Prefetch, Subquery

from ..models import Conversation, Message, PinnedConversation
from .conversations import active_members_queryset, user_conversation_ids


def listed_conversations(user):
    """The conversations *user* is in, most recently active first, with the
    rows a page of them needs loaded."""
    last_message = (
        Message.objects.filter(conversation=OuterRef("pk"), deleted_at__isnull=True)
        .order_by("-created_at")
        .values("uuid")[:1]
    )
    return (
        Conversation.objects.filter(uuid__in=user_conversation_ids(user))
        .select_related("created_by")
        .prefetch_related(
            Prefetch("members", queryset=active_members_queryset()), "groups"
        )
        .annotate(last_message_uuid=Subquery(last_message))
        .order_by("-updated_at", "-uuid")
    )


def with_reader_state(user, conversations):
    """*conversations* (rows of ``listed_conversations``) carrying what is
    *user*'s own: ``unread_count``, ``is_pinned``, ``pin_position`` and
    ``last_message``."""
    conversations = list(conversations)
    last_messages = {
        message.pk: message
        for message in Message.objects.filter(
            pk__in=[c.last_message_uuid for c in conversations if c.last_message_uuid]
        )
        .select_related("author")
        .prefetch_related("attachments")
    }
    positions = dict(
        PinnedConversation.objects.filter(
            owner=user, conversation__in=conversations
        ).values_list("conversation_id", "position")
    )
    for conversation in conversations:
        own = next(
            (m for m in conversation.members.all() if m.user_id == user.id), None
        )
        conversation.unread_count = own.unread_count if own else 0
        conversation.pin_position = positions.get(conversation.pk)
        conversation.is_pinned = conversation.pk in positions
        conversation.last_message = last_messages.get(conversation.last_message_uuid)
    return conversations


def conversation_row(user, conversation_uuid):
    """One conversation *user* is in, ready to serialize, or None."""
    rows = with_reader_state(
        user, listed_conversations(user).filter(pk=conversation_uuid)
    )
    return rows[0] if rows else None
