"""The events the notifications module announces."""

from rest_framework import serializers

from workspace.core.events import Event


class NotificationCreated(Event):
    """A notification for its recipient, caused by its actor.

    The page reads the notification itself from the API.
    """

    type = "notifications.notification.created"

    uuid = serializers.UUIDField()

    @staticmethod
    def recipients(notification, context):
        return [notification.recipient_id]


class UnreadChanged(Event):
    """How many notifications the reader has not read: recounted by the
    stream, emitted by nobody."""

    type = "notifications.unread.changed"

    count = serializers.IntegerField()
