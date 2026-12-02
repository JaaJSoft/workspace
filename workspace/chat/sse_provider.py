import time

from workspace.core.events import envelope
from workspace.core.sse_registry import MailboxSSEProvider

from .events import UnreadChanged
from .services.conversations import get_unread_counts

SLUG = "chat"

# The least time between two recounts of what a reader has not read.
_UNREAD_INTERVAL = 5


class ChatSSEProvider(MailboxSSEProvider):
    """What happens in the reader's conversations, as the services emit it,
    and the unread counts, which the stream recounts."""

    slug = SLUG

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)
        self._last_unread = 0
        self._unread_owed = False

    def _unread(self):
        self._last_unread = time.monotonic()
        self._unread_owed = False
        return (envelope(UnreadChanged, get_unread_counts(self.user)), None)

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of these counts.
        return [self._unread(), *super().get_initial_events()]

    def poll(self, cache_value):
        events = super().poll(cache_value)
        # A recount held back by the interval is owed: the next poll sends it,
        # or the counts of a burst would stop at its first message.
        self._unread_owed = self._unread_owed or cache_value is not None
        if (
            self._unread_owed
            and time.monotonic() - self._last_unread >= _UNREAD_INTERVAL
        ):
            events.append(self._unread())
        return events
