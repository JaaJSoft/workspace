"""Pinned conversations, each person's own, and pinned messages, shared by a
conversation."""

from django.db.models import Max

from ..models import Conversation, PinnedConversation, PinnedMessage
from .notifications import notify_conversation_members, push_conversation_event


def pin_conversation(user, conversation_id):
    """Pin the conversation for *user*, after their other pins. Idempotent."""
    last = PinnedConversation.objects.filter(owner=user).aggregate(
        last=Max("position")
    )["last"]
    # get_or_create avoids the exists()+create() race that would otherwise
    # 500 on the unique constraint when a client double-submits.
    PinnedConversation.objects.get_or_create(
        owner=user,
        conversation_id=conversation_id,
        defaults={"position": (last or 0) + 1},
    )


def unpin_conversation(user, conversation_id):
    PinnedConversation.objects.filter(
        owner=user, conversation_id=conversation_id
    ).delete()


def pinned_conversations(user):
    """The conversations *user* pinned, in the order they keep them."""
    return Conversation.objects.filter(pins__owner=user).order_by(
        "pins__position", "pins__created_at"
    )


def reorder_pinned_conversations(user, conversations):
    """Give *user*'s pins the order of *conversations*, the whole list of them."""
    pins = {
        pin.conversation_id: pin
        for pin in PinnedConversation.objects.filter(owner=user)
    }
    moved = []
    for position, conversation in enumerate(conversations):
        pin = pins[conversation.pk]
        pin.position = position
        moved.append(pin)
    PinnedConversation.objects.bulk_update(moved, ["position"])


def pin_message(message, user):
    """Pin *message* in its conversation, for everyone in it. Idempotent."""
    PinnedMessage.objects.get_or_create(
        conversation_id=message.conversation_id,
        message=message,
        defaults={"pinned_by": user},
    )
    notify_conversation_members(message.conversation, exclude_user=user)


def unpin_message(message, user):
    deleted, _rows = PinnedMessage.objects.filter(
        conversation_id=message.conversation_id, message=message
    ).delete()
    if not deleted:
        return
    push_conversation_event(
        message.conversation,
        {
            "type": "message_unpinned",
            "conversation_id": str(message.conversation_id),
            "message_id": str(message.uuid),
            "unpinned_by": {"id": user.id, "username": user.username},
        },
        exclude_user=user,
    )
