"""A user's stream as a test reads it: opened, woken and ticked by hand.

The same reading as a real connection (``core.views.sse.UserStream``), without
the HTTP body around it, and narrowed to the providers a test is about.
"""

from workspace.core.views.sse import UserStream


def told(events):
    """``(type, data)`` of each event a stream returned."""
    return [(event["type"], event["data"]) for _slug, event, _position in events]


class OpenStream:
    """One connection of *user*, keeping only the providers of *slugs* when
    some are named. ``cursor`` is where the page says it stood."""

    def __init__(self, user, *slugs, cursor=None):
        self._stream = UserStream(user, cursor)
        if slugs:
            self._stream.providers = {
                slug: provider
                for slug, provider in self._stream.providers.items()
                if slug in slugs
            }
        # The last answer whole, each event as ``(slug, envelope, position)``.
        self.sent = []

    @property
    def cursor(self):
        """Where a page that applied everything sent so far resumes from."""
        return self._stream.cursor

    def provider(self, slug):
        return self._stream.providers[slug]

    def _answer(self, events):
        self.sent = events
        return told(events)

    def open(self):
        """What the connection starts with."""
        return self._answer(self._stream.open())

    def wake(self, *slugs, dirty=True):
        """A notification for *slugs*, every provider of the stream by default."""
        notified = dict.fromkeys(slugs or self._stream.providers, dirty)
        return self._answer(self._stream.advance(notified))

    def tick(self):
        """A look without a notification, as every few seconds."""
        return self._answer(self._stream.advance())
