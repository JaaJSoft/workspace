"""What the stream told a user about their files, read from their log."""

from workspace.core.sse_registry import read_user_events
from workspace.files.sse_provider import SLUG


def told(user):
    """``(type, data)`` of every files event queued for *user*, in order.

    The read takes nothing out, so asserting on what one user was told leaves
    the others intact. LocMemCache is process-global: a test reading it clears
    the cache in ``setUp`` and ``tearDown``.
    """
    entries, _position = read_user_events(SLUG, user.pk)
    return [(event["type"], event["data"]) for _position, event in entries]
