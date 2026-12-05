"""The events the notifications module announces."""

from rest_framework import serializers

from workspace.core.events import Event


class _AboutANotification(Event):
    """Told to its recipient alone, on every page they have open. The page
    reads the notification itself from the API."""

    uuid = serializers.UUIDField()

    @staticmethod
    def recipients(notification, context):
        return [notification.recipient_id]


class NotificationCreated(_AboutANotification):
    """A notification for its recipient, caused by its actor."""

    type = "notifications.notification.created"


class NotificationUpdated(_AboutANotification):
    """Its source made news again before it was read: it now says the latest,
    caused by its actor, and is back at the top of the list."""

    type = "notifications.notification.updated"


class NotificationRead(_AboutANotification):
    """Read by its actor. With no actor, what it was about settled by itself
    (a task completed) and nobody has to read it any more."""

    type = "notifications.notification.read"


class NotificationUnread(_AboutANotification):
    """Put back among the unread ones by its actor."""

    type = "notifications.notification.unread"


class NotificationDeleted(_AboutANotification):
    """Gone for good: deleted by its actor or, with no actor, pruned for its
    age or taken along by what it was about."""

    type = "notifications.notification.deleted"


class UnreadChanged(Event):
    """How many notifications the reader has not read: recounted by the
    stream, emitted by nobody."""

    type = "notifications.unread.changed"

    count = serializers.IntegerField()
