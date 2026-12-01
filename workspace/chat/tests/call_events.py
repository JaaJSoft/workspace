"""What the chat mailbox holds of a user's call events, for the call tests."""

from workspace.chat.services.notifications import SSE_SLUG
from workspace.core.sse_registry import mailbox_head, read_user_events


def queue_position(user_id):
    """Where *user_id*'s mailbox stands: pass it back to read what follows."""
    return mailbox_head(SSE_SLUG, user_id)


def call_events(user_id, after=0):
    """The call events queued for *user_id* past *after*, oldest first."""
    entries, _cursor = read_user_events(SSE_SLUG, user_id, after)
    return [payload for _seq, payload in entries if payload["type"].startswith("call_")]
