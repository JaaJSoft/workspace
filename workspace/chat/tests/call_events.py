"""What the chat mailbox holds of a user's call events, for the call tests."""

from workspace.chat.sse_provider import SLUG
from workspace.core.events import envelope
from workspace.core.sse_registry import push_user_event

from .stream import told


def call_events(user_id, after=0):
    """The call events queued for *user_id* past *after*, oldest first.

    Each one as ``(event_type, data)``.
    """
    return [
        (event_type, data)
        for event_type, data in told(user_id, after)
        if event_type.startswith("chat.call")
    ]


def queue_call_event(user_id, event_cls, data, *, dirty=True):
    """Queue an *event_cls* for *user_id* as the mailbox takes it from ``emit()``."""
    push_user_event(SLUG, user_id, envelope(event_cls, data), dirty=dirty)
