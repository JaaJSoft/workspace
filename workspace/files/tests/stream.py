"""What the stream told a user about their files, read from their mailbox."""

from workspace.core.sse_registry import read_user_events
from workspace.files.sse_provider import SLUG


def told(user):
    """``(type, data)`` of every files event queued for *user*, in order.

    The read is non-destructive, so asserting on one user's mailbox leaves
    the others intact. LocMemCache is process-global: a test reading it clears
    the cache in ``setUp`` and ``tearDown``.
    """
    entries, _cursor = read_user_events(SLUG, user.pk, 0)
    return [(event["type"], event["data"]) for _seq, event in entries]
