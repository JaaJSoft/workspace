"""Pinned conversations, each person's own, and pinned messages, shared by a
conversation."""

from django.db import transaction
from django.db.models import Max

from workspace.users.serializers import UserSummarySerializer

from ..models import Conversation, PinnedConversation, PinnedMessage
from .conversations import user_conversation_ids
from .deletion import lock_live_message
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


def forget_pins(conversation_id, user_ids):
    """Drop the pin each of *user_ids* had on a conversation they are out of."""
    PinnedConversation.objects.filter(
        conversation_id=conversation_id, owner_id__in=user_ids
    ).delete()


def pinned_conversations(user):
    """The conversations *user* pinned, in the order they keep them.

    Only those they are still in: a pin left on a conversation they are out
    of is one they could neither see nor take off.
    """
    return Conversation.objects.filter(
        pins__owner=user, pk__in=user_conversation_ids(user)
    ).order_by("pins__position", "pins__created_at")


def reorder_pinned_conversations(user, conversations):
    """Give *user*'s pins the order of *conversations*, the whole list of them.

    A conversation unpinned since the list was read is skipped: the caller
    refuses the order once this returns.
    """
    pins = {
        pin.conversation_id: pin
        for pin in PinnedConversation.objects.filter(owner=user)
    }
    moved = []
    for position, conversation in enumerate(conversations):
        pin = pins.get(conversation.pk)
        if pin is None:
            continue
        pin.position = position
        moved.append(pin)
    PinnedConversation.objects.bulk_update(moved, ["position"])


def pin_message(message, user):
    """Pin *message* for everyone in its conversation; False if it was deleted.

    Idempotent.
    """
    with transaction.atomic():
        # Before the message, the order of a clear: the pin's row references
        # the conversation, whose lock a clear holds while it deletes messages.
        Conversation.objects.select_for_update(no_key=True).filter(
            pk=message.conversation_id
        ).exists()
        if not lock_live_message(message):
            return False
        _pin, created = PinnedMessage.objects.get_or_create(
            conversation_id=message.conversation_id,
            message=message,
            defaults={"pinned_by": user},
        )
    if created:
        notify_conversation_members(message.conversation, exclude_user=user)
    return True


def unpin_message(message, user):
    deleted, _rows = PinnedMessage.objects.filter(
        conversation_id=message.conversation_id, message=message
    ).delete()
    if not deleted:
        return
    push_conversation_event(
        message.conversation,
        "chat.message.unpinned",
        {
            "uuid": str(message.uuid),
            "conversation": str(message.conversation_id),
            "unpinned_by": dict(UserSummarySerializer(user).data),
        },
        exclude_user=user,
    )
