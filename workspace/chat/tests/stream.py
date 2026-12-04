"""What the chat stream told a user, read from their log.

The read takes nothing out, so asserting on what one user was told leaves the
others intact, and every test starts on empty logs (``workspace.test_runner``).
"""

from workspace.chat.sse_provider import SLUG
from workspace.core.sse_registry import log_head, read_user_events


def queue_position(user_id):
    """Where *user_id*'s log stands: pass it back to read what follows."""
    return log_head(user_id)


def envelopes(user_id, after=None):
    """The chat events queued for *user_id* past *after*, whole, oldest first."""
    entries, _position = read_user_events(SLUG, user_id, after)
    return [event for _position, event in entries]


def told(user_id, after=None):
    """The same events, each one as ``(type, data)``."""
    return [(event["type"], event["data"]) for event in envelopes(user_id, after)]


def sent(events):
    """``(type, data)`` of each event a provider or a stream returned."""
    return [(event["type"], event["data"]) for event in events]
