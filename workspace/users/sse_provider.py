import time

from workspace.core.events import envelope
from workspace.core.sse_registry import MailboxSSEProvider
from workspace.users.events import PresenceChanged
from workspace.users.services import presence_stream

# Statuses also change by the clock alone (online turns away after two idle
# minutes), so a stream re-reads them on a timer rather than on a notification.
POLL_INTERVAL = 10  # seconds


class PresenceSSEProvider(MailboxSSEProvider):
    """Streams the presence of the users the viewer watches.

    Every event is a map of user id to status. The one sent on connect names
    every watched user, the following ones only those whose status moved:
    told by whoever chose a status, or found by re-reading them.
    """

    slug = PresenceChanged.stream

    def __init__(self, user, last_event_id):
        super().__init__(user, last_event_id)
        self._watched = set()
        self._sent = {}
        self._last_check = 0

    @staticmethod
    def _event(statuses):
        return (envelope(PresenceChanged, presence_stream.as_payload(statuses)), None)

    def get_initial_events(self):
        # Not left to the pages: a hidden one holds back the re-sync it would
        # send its ids again on.
        presence_stream.keep_watching(self.user.id)
        self._watched = presence_stream.watched_user_ids(self.user.id)
        self._sent = presence_stream.statuses_of(self._watched)
        self._last_check = time.monotonic()
        return [self._event(self._sent), *super().get_initial_events()]

    def poll(self, cache_value):
        events = super().poll(cache_value)
        if events:
            # What someone just chose is newer than the statuses this process
            # last read: re-reading them stale would send the old one back.
            presence_stream.forget_instance_statuses()
            for event, _resume_point in events:
                for user_id, status in event["data"].items():
                    self._sent[int(user_id)] = status

        if cache_value is not None:
            # The viewer's pages watched new ids: answer for them right away.
            self._watched = presence_stream.watched_user_ids(self.user.id)
        elif time.monotonic() - self._last_check < POLL_INTERVAL:
            return events
        self._last_check = time.monotonic()

        current = presence_stream.statuses_of(self._watched)
        changes = {
            uid: status
            for uid, status in current.items()
            if self._sent.get(uid) != status
        }
        self._sent = current
        if changes:
            events.append(self._event(changes))
        return events
