from workspace.core.events import envelope
from workspace.core.sse_registry import SSEProvider

from .events import UnreadChanged
from .services.notifications import get_unread_count

SLUG = "notifications"


class NotificationsSSEProvider(SSEProvider):
    """The unread count of the reader's notifications, which the stream
    recounts. The notifications themselves are emitted as they are created."""

    slug = SLUG

    def __init__(self, user, resumed=False):
        super().__init__(user, resumed)
        self._count_owed = False

    def _count(self):
        # Owed until it is read: a count that fails is tried again.
        self._count_owed = True
        count = get_unread_count(self.user)
        self._count_owed = False
        return envelope(UnreadChanged, {"count": count})

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of this count. The next poll counts again.
        return [self._count()]

    def poll(self, dirty):
        return [self._count()] if dirty or self._count_owed else []
