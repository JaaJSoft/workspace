"""Someone typing in a conversation: a signal to the others, nothing stored."""

from workspace.core.events import emit

from ..events import TypingStarted
from ..models import Conversation


def started_typing(conversation_id, user):
    """Tell the people of the conversation that *user* is typing in it."""
    emit(TypingStarted, Conversation(pk=conversation_id), actor=user)
