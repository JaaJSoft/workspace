import time

from workspace.core.sse_registry import SSEProvider
from workspace.users.services import presence_stream

# Statuses also change by the clock alone (online turns away after two idle
# minutes), so a stream re-reads them on a timer rather than on a notification.
POLL_INTERVAL = 10  # seconds

PRESENCE_CHANGED = "users.presence.changed"


class PresenceSSEProvider(SSEProvider):
    """Streams the presence of the users the viewer watches.

    Every event is a map of user id to status. The one sent on connect names
    every watched user, the following ones only those whose status moved.
    """

    events = frozenset({PRESENCE_CHANGED})

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)
        self._watched = set()
        self._sent = {}
        self._last_check = 0

    def get_initial_events(self):
        # Not left to the pages: a hidden one holds back the re-sync it would
        # send its ids again on.
        presence_stream.keep_watching(self.user.id)
        self._watched = presence_stream.watched_user_ids(self.user.id)
        self._sent = presence_stream.statuses_of(self._watched)
        self._last_check = time.monotonic()
        return [(PRESENCE_CHANGED, presence_stream.as_payload(self._sent), None)]

    def poll(self, cache_value):
        if cache_value is not None:
            # The viewer's pages watched new ids: answer for them right away.
            self._watched = presence_stream.watched_user_ids(self.user.id)
        elif time.monotonic() - self._last_check < POLL_INTERVAL:
            return []
        self._last_check = time.monotonic()

        current = presence_stream.statuses_of(self._watched)
        changes = {
            uid: status
            for uid, status in current.items()
            if self._sent.get(uid) != status
        }
        self._sent = current
        if not changes:
            return []
        return [(PRESENCE_CHANGED, presence_stream.as_payload(changes), None)]
