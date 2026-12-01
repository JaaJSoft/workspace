"""What the chat mailbox holds of a user's call events, for the call tests."""

from workspace.chat.services.notifications import SSE_SLUG
from workspace.core.sse_registry import mailbox_head, read_user_events


def queue_position(user_id):
    """Where *user_id*'s mailbox stands: pass it back to read what follows."""
    return mailbox_head(SSE_SLUG, user_id)


def call_events(user_id, after=0):
    """The call events queued for *user_id* past *after*, oldest first.

    Each one as ``(event_type, data)``.
    """
    entries, _cursor = read_user_events(SSE_SLUG, user_id, after)
    return [
        (event_type, data)
        for _seq, event_type, data in entries
        if event_type.startswith("chat.call")
    ]
