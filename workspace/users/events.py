"""The events the users module announces."""

from workspace.core.events import Event

from .services import presence_stream


class PresenceChanged(Event):
    """Who is around: a map of user id to status.

    Emitted by someone choosing their status, to whoever has them on screen.
    The stream also sends it by itself, for what the clock alone changes
    (online turns away after a while) and for a page that arrives.
    """

    type = "users.presence.changed"
    stream = "presence"

    def to_representation(self, statuses):
        return presence_stream.as_payload(statuses)

    @staticmethod
    def recipients(statuses, context):
        return {*presence_stream.watchers_of(statuses), *statuses}
