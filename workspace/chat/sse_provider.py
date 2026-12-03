import logging
import time

from workspace.core.events import envelope
from workspace.core.sse_registry import SSEProvider

from .events import UnreadChanged
from .services.conversations import get_unread_counts

logger = logging.getLogger(__name__)

SLUG = "chat"

# The least time between two recounts of what a reader has not read.
_UNREAD_INTERVAL = 5


class ChatSSEProvider(SSEProvider):
    """The unread counts of the reader's conversations, which the stream
    recounts. What happens in them is emitted by the services."""

    slug = SLUG

    def __init__(self, user, resumed=False):
        super().__init__(user, resumed)
        self._last_unread = 0
        self._unread_owed = False

    def _unread(self):
        # Owed until it is read: a count that fails is tried again.
        self._unread_owed = True
        counts = get_unread_counts(self.user)
        self._last_unread = time.monotonic()
        self._unread_owed = False
        return envelope(UnreadChanged, counts)

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of these counts. The next poll counts again.
        return [self._unread()]

    def poll(self, dirty):
        # A recount held back by the interval is owed: the next poll sends it,
        # or the counts of a burst would stop at its first message.
        self._unread_owed = self._unread_owed or bool(dirty)
        if (
            not self._unread_owed
            or time.monotonic() - self._last_unread < _UNREAD_INTERVAL
        ):
            return []
        # A recount that fails stays owed, and waits an interval of its own.
        try:
            return [self._unread()]
        except Exception:
            logger.exception("Could not recount the unread messages")
            self._last_unread = time.monotonic()
            return []
