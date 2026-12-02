"""What the chat stream told a user, read from their mailbox.

The read is non-destructive, so asserting on one user's mailbox leaves the
others intact. LocMemCache is process-global: a test reading it clears the
cache in ``setUp`` and ``tearDown``.
"""

from workspace.chat.sse_provider import SLUG
from workspace.core.sse_registry import mailbox_head, read_user_events


def queue_position(user_id):
    """Where *user_id*'s mailbox stands: pass it back to read what follows."""
    return mailbox_head(SLUG, user_id)


def envelopes(user_id, after=0):
    """The events queued for *user_id* past *after*, whole, oldest first."""
    entries, _cursor = read_user_events(SLUG, user_id, after)
    return [event for _seq, event in entries]


def told(user_id, after=0):
    """The same events, each one as ``(type, data)``."""
    return [(event["type"], event["data"]) for event in envelopes(user_id, after)]


def sent(events):
    """``(type, data)`` of each event a provider returned."""
    return [(event["type"], event["data"]) for event, _resume_point in events]
