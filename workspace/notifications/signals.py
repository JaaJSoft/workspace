"""Signal handlers of the notifications app, wired in ``apps.ready()``."""

from django.contrib.auth import get_user_model

from .services.notifications import announce_deleted


def handle_notification_deleted(sender, instance, origin, **kwargs):
    """Every way a notification goes crosses here: its recipient deleting it,
    the nightly prune, and the cascade from what it was about, which no
    service of this module sees."""
    if isinstance(origin, get_user_model()) and origin.pk == instance.recipient_id:
        # Going with its recipient's account: nobody is left to tell.
        return
    announce_deleted(instance)
