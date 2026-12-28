from django.conf import settings
from django.db import models
from django.utils import timezone

from workspace.common.uuids import uuid_v7_or_v4


class Call(models.Model):
    """Where the people of a conversation meet. It outlives each meeting: the
    same one opens every time."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    # What it belongs to: the slug of a CallSource, and a row of its module.
    source_type = models.CharField(max_length=32)
    source_uuid = models.UUIDField()
    # When the first of the people who are in it came in, None while it is empty.
    live_since = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source_type", "source_uuid"], name="one_call_per_source"
            ),
        ]

    def __str__(self):
        return f"Call of {self.source_type} {self.source_uuid}"

    @property
    def seconds_live(self):
        """How long someone has been in it, for a call that is live."""
        return int((timezone.now() - self.live_since).total_seconds())


class Participant(models.Model):
    """Someone in a call, for as long as they stay: leaving deletes the row."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    # Without an index of its own: the constraint below starts with it.
    call = models.ForeignKey(
        Call, on_delete=models.CASCADE, related_name="participants", db_index=False
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["call", "user"], name="one_participant_per_user"
            ),
        ]

    def __str__(self):
        return f"{self.user_id} in {self.call_id}"
