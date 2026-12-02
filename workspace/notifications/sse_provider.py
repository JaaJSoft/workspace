from workspace.core.events import envelope
from workspace.core.sse_registry import SSEProvider

from .events import UnreadChanged
from .services.notifications import get_unread_count

SLUG = "notifications"


class NotificationsSSEProvider(SSEProvider):
    """The unread count of the reader's notifications, which the stream
    recounts. The notifications themselves are emitted as they are created."""

    slug = SLUG

    def _count(self):
        return envelope(UnreadChanged, {"count": get_unread_count(self.user)})

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of this count.
        return [self._count()]

    def poll(self, dirty):
        return [self._count()] if dirty else []
