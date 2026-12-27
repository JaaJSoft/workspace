"""Signal handlers of the ai app, wired in ``apps.ready()``."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import QuerySet

from .models import AITask
from .services.ai_task import announce_deleted
from .services.image_edit_blobs import delete_task_pictures


def handle_task_deleted(sender, instance, origin, **kwargs):
    """A task has no service that deletes it: the nightly purge and the admin
    both end here."""
    if instance.task_type in (
        AITask.TaskType.IMAGE_EDIT,
        AITask.TaskType.IMAGE_PROMPT,
    ):
        # Taken off the instance once the deletion ends.
        pk = instance.pk
        transaction.on_commit(lambda: delete_task_pictures(pk))
    deleted = origin.model if isinstance(origin, QuerySet) else type(origin)
    if issubclass(deleted, get_user_model()):
        # Only its owner's account takes a task along, deleted alone or
        # among others: nobody is left to tell.
        return
    announce_deleted(instance)
