"""Conversations started for a question asked in passing.

One is listed nowhere, so that a quick question leaves nothing behind in Chat.
It is kept as soon as there is a reason to come back to it: its person opens
or pins it, or its assistant is to write in it again later. The others are
purged (``purge_orphan_attachments``).
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from workspace.core.events import emit

from ..events import ConversationKept
from ..models import Conversation, Message

# Counted from the last message. Long enough to come back to an answer from
# its notification.
RETENTION = timedelta(days=7)


def keep_conversation(conversation_id, by=None):
    """Make the conversation one like any other. Nothing to do for one that
    already is."""
    if not Conversation.objects.filter(pk=conversation_id, is_temporary=True).exists():
        return
    with transaction.atomic():
        kept = Conversation.objects.filter(
            pk=conversation_id, is_temporary=True
        ).update(is_temporary=False)
        if not kept:
            return
        conversation = Conversation.objects.get(pk=conversation_id)
        emit(ConversationKept, conversation, actor=by)
        if not conversation.title and _is_answered(conversation_id):
            _ask_for_a_title(conversation_id)


def _is_answered(conversation_id):
    messages = Message.objects.filter(
        conversation_id=conversation_id, deleted_at__isnull=True
    )
    return messages.values("author").distinct().count() > 1


def _ask_for_a_title(conversation_id):
    """An answer names its conversation, except a temporary one: no list
    shows it."""
    from workspace.ai.tasks.chat import generate_conversation_title

    transaction.on_commit(
        lambda: generate_conversation_title.delay(str(conversation_id)), robust=True
    )


def expired_conversations():
    """The temporary conversations nobody came back to."""
    return Conversation.objects.filter(
        is_temporary=True, updated_at__lt=timezone.now() - RETENTION
    )
