"""Bringing people into a conversation."""

from django.db import transaction

from ..models import ConversationMember
from .group_changes import member_added
from .threads import mark_conversation_threads_read


@transaction.atomic
def add_member(conversation, user, by=None):
    """Make *user* a member of *conversation*: ``(membership, added)``.

    Someone who had left comes back as a plain member with nothing unread;
    someone already in is returned as they are, ``added`` false. *by* is who
    brings them in.
    """
    membership, created = ConversationMember.objects.get_or_create(
        conversation=conversation, user=user
    )
    if not created:
        if membership.left_at is None:
            return membership, False
        membership.left_at = None
        membership.unread_count = 0
        membership.role = ConversationMember.Role.MEMBER
        membership.save(update_fields=["left_at", "unread_count", "role"])
        # The badge restarts at zero, so the thread counters it used to
        # contain must restart with it.
        mark_conversation_threads_read([user.id], conversation.pk)
    member_added(membership, by)
    return membership, True
