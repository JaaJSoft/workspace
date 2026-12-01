import logging

from workspace.core.sse_registry import SSEProvider

from .services.notifications import get_unread_count

logger = logging.getLogger(__name__)

UNREAD_CHANGED = "notifications.unread.changed"


class NotificationsSSEProvider(SSEProvider):
    events = frozenset({UNREAD_CHANGED})

    def get_initial_events(self):
        # A failure is the caller's to log: it also has to say that its answer
        # is short of this count.
        return [(UNREAD_CHANGED, {"count": get_unread_count(self.user)}, None)]

    def poll(self, cache_value):
        if cache_value is None:
            return []
        try:
            count = get_unread_count(self.user)
            return [(UNREAD_CHANGED, {"count": count}, None)]
        except Exception:
            logger.exception("Failed notification poll for user %s", self.user.id)
            return []
