import logging

from workspace.core.events import envelope
from workspace.core.sse_registry import MailboxSSEProvider

from .events import UnreadChanged
from .services.notifications import get_unread_count

logger = logging.getLogger(__name__)

SLUG = "notifications"


class NotificationsSSEProvider(MailboxSSEProvider):
    """The reader's notifications as they are created, and their unread
    count, which the stream recounts."""

    slug = SLUG

    def _count(self):
        return (envelope(UnreadChanged, {"count": get_unread_count(self.user)}), None)

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of this count.
        return [self._count(), *super().get_initial_events()]

    def poll(self, cache_value):
        events = super().poll(cache_value)
        if cache_value is None:
            return events
        try:
            events.append(self._count())
        except Exception:
            logger.exception("Failed notification poll for user %s", self.user.id)
        return events
