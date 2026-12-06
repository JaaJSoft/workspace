"""Signal handlers of the ai app, wired in ``apps.ready()``."""

from django.contrib.auth import get_user_model
from django.db.models import QuerySet

from .services.ai_task import announce_deleted


def handle_task_deleted(sender, instance, origin, **kwargs):
    """A task has no service that deletes it: the nightly purge and the admin
    both end here."""
    deleted = origin.model if isinstance(origin, QuerySet) else type(origin)
    if issubclass(deleted, get_user_model()):
        # Only its owner's account takes a task along, deleted alone or
        # among others: nobody is left to tell.
        return
    announce_deleted(instance)
