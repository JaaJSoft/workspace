import functools
import operator

from django.conf import settings
from django.db import models

from workspace.common.uuids import uuid_v7_or_v4

# Notification source FKs, in declaration order. Single source of truth: the
# check constraint below is built from it, tasks.py derives the push-cooldown
# attribute names from it, and services/notifications.py maps model labels onto
# it. Adding a source means adding the FK and one name here.
SOURCE_FIELD_NAMES = (
    "conversation",
    "file",
    "task",
    "event",
    "poll",
    "mail_message",
    "album",
)


def _at_most_one_source_condition():
    """Every source FK null, or exactly one of them set.

    Written as a loop rather than by hand because each new source adds a branch
    that has to repeat every other field, so the hand-written form grows
    quadratically and drifts silently.
    """
    branches = [
        models.Q(**{f"{name}__isnull": True for name in SOURCE_FIELD_NAMES}),
        *(
            models.Q(
                **{f"{name}__isnull": name != chosen for name in SOURCE_FIELD_NAMES}
            )
            for chosen in SOURCE_FIELD_NAMES
        ),
    ]
    return functools.reduce(operator.or_, branches)


class Notification(models.Model):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    # Served by the index on (recipient, -created_at), which starts with it.
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        db_index=False,
    )
    origin = models.CharField(max_length=50)
    icon = models.CharField(max_length=50)
    priority = models.CharField(
        max_length=6, choices=Priority.choices, default=Priority.NORMAL
    )
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True, default="")
    url = models.CharField(max_length=500, blank=True, default="")
    # Merge channel within a source: notify_stream only merges rows sharing a
    # stream, so the reminder crons ("reminder") can never overwrite a mention
    # or an invitation created on the default stream ("").
    stream = models.CharField(max_length=20, blank=True, default="")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Source object refs: usually the container the user opens (mail_message
    # is the exception - the message itself is the unit opened). At most one
    # may be set (see constraint); all-null means a sourceless announcement.
    # CASCADE only covers hard deletion; a soft-deleting source (mail) settles
    # its own unread notifications - see settle_message_notifications.
    conversation = models.ForeignKey(
        "chat.Conversation",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    file = models.ForeignKey(
        "files.File",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    task = models.ForeignKey(
        "projects.Task",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    event = models.ForeignKey(
        "calendar.Event",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    poll = models.ForeignKey(
        "calendar.Poll",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    mail_message = models.ForeignKey(
        "mail.MailMessage",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    album = models.ForeignKey(
        "photos.Album",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["recipient", "-created_at"]),
            # Partial index for the unread badge query
            # `filter(recipient=u, read_at__isnull=True).count()`. Excluding
            # read rows keeps the index small (badge accuracy matters far
            # more than read-history queries, which never filter on read_at
            # in isolation - see workspace/notifications/views.py).
            models.Index(
                fields=["recipient"],
                name="notif_unread_partial",
                condition=models.Q(read_at__isnull=True),
            ),
            models.Index(
                fields=["recipient", "origin", "read_at"], name="notif_rcpt_origin_read"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                name="notif_at_most_one_source",
                condition=_at_most_one_source_condition(),
            ),
        ]

    def __str__(self):
        return f"{self.title} -> {self.recipient}"

    @property
    def is_read(self):
        return self.read_at is not None


class PushSubscription(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )
    endpoint = models.URLField(max_length=500, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"PushSubscription({self.user.username}, {self.endpoint[:40]}...)"
