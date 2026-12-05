"""Signal handlers of the ai app, wired in ``apps.ready()``."""

from django.contrib.auth import get_user_model
from django.db.models import QuerySet

from workspace.core.events import emit

from .events import TaskDeleted, task_readers


def handle_task_deleted(sender, instance, origin, **kwargs):
    """A task has no service that deletes it: the nightly purge and the admin
    both end here."""
    deleted = origin.model if isinstance(origin, QuerySet) else type(origin)
    if issubclass(deleted, get_user_model()):
        # Only its owner's account takes a task along, deleted alone or
        # among others: nobody is left to tell.
        return
    emit(
        TaskDeleted,
        # Its identifier is taken off the instance once the deletion ends,
        # before the event is built.
        {"uuid": instance.pk},
        to=task_readers(instance.owner_id, instance.task_type),
    )
