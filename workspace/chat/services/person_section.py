"""The *Conversations* section of a contact's page in People: what the viewer
and the account linked to the contact talk in together."""

from django.utils import timezone

from workspace.common.dates import time_ago

from ..models import Conversation
from .avatar import avatar_initial_for
from .conversations import display_name_for, held_by, user_conversation_ids


def is_person_section_visible(user, person):
    """Whether *person* has an account, other than the viewer's own."""
    return person.linked_user_id is not None and person.linked_user_id != user.pk


def person_conversations(user, person):
    """The conversations *user* is in with the account of *person*, most
    recently active first, each labelled the way the chat sidebar does."""
    if not is_person_section_visible(user, person):
        return []
    partner = person.linked_user
    now = timezone.now()
    conversations = list(
        Conversation.objects.filter(
            held_by([partner.pk]), pk__in=user_conversation_ids(user)
        ).order_by("-updated_at", "-uuid")
    )
    for conversation in conversations:
        kind, title = conversation.kind, conversation.title
        conversation.display_name = display_name_for(kind, title, partner)
        conversation.avatar_initial = avatar_initial_for(kind, title, partner)
        conversation.time_ago = time_ago(conversation.updated_at, now=now)
    return conversations
