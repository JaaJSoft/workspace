"""Signal handlers of the notifications app, wired in ``apps.ready()``."""

from django.contrib.auth import get_user_model
from django.db.models import QuerySet

from .services.notifications import announce_deleted


def _goes_with_its_recipient(notification, origin):
    """Whether the deletion that takes *notification* started from its
    recipient's account, deleted alone or among others.

    Another account's deletion reaches it too, through what it was about (a
    conversation that account made): its recipient is still there to tell.
    """
    User = get_user_model()
    if isinstance(origin, User):
        return origin.pk == notification.recipient_id
    if isinstance(origin, QuerySet) and issubclass(origin.model, User):
        # The accounts go last: their rows are still there to ask.
        return origin.filter(pk=notification.recipient_id).exists()
    return False


def handle_notification_deleted(sender, instance, origin, **kwargs):
    """Every way a notification goes crosses here: its recipient deleting it,
    the nightly prune, and the cascade from what it was about, which no
    service of this module sees."""
    if _goes_with_its_recipient(instance, origin):
        # Nobody is left to tell.
        return
    announce_deleted(instance)
