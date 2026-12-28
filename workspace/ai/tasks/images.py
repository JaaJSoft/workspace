"""Celery task of the image viewer's AI edit."""

import logging
from http import HTTPStatus

from celery import shared_task
from django.utils.translation import gettext

from workspace.ai.services.ai_task import TaskNotPending, ai_task_lifecycle
from workspace.common.logging import scrub
from workspace.common.task_priority import INTERACTIVE_PRIORITY

logger = logging.getLogger(__name__)


def _may_still_edit(owner, file_uuid):
    """Asked again when the task runs: access can be lost while it waits."""
    from workspace.files.actions import ActionRegistry
    from workspace.files.queries import get_permission, reachable_among
    from workspace.files.services.scanning.policy import blocked_reason

    node = next(iter(reachable_among(owner, [file_uuid])), None)
    return (
        owner.is_active
        and node is not None
        and blocked_reason(node) is None
        and ActionRegistry.is_action_available(
            "ai_edit_image", owner, node, permission=get_permission(owner, node)
        )
    )


def _fail(ai_task, message):
    ai_task.status = ai_task.Status.FAILED
    ai_task.error = message


def _draw(ai_task, picture):
    from workspace.ai.services import image_edit_blobs as blobs
    from workspace.ai.services.image import ImageGenerationError, ai_edit_image

    data = ai_task.input_data
    try:
        image = ai_edit_image(picture, data["prompt"], data["size"])
    except ImageGenerationError as error:
        if error.status == HTTPStatus.BAD_REQUEST:
            _fail(ai_task, gettext("The image model refused this request."))
        else:
            logger.exception("AI image edit failed: task=%s", scrub(ai_task.pk))
            _fail(ai_task, gettext("Image editing failed."))
        return
    blobs.store(blobs.result_name(ai_task.pk), image)


def _reword(ai_task, picture):
    from workspace.ai.services.edit_prompts import (
        PromptRefinementError,
        refine_edit_prompt,
    )

    try:
        ai_task.result = refine_edit_prompt(picture, ai_task.input_data["prompt"])
    except PromptRefinementError:
        _fail(ai_task, gettext("The prompt could not be reworded."))


def _run(ai_task, source):
    from workspace.ai.services import image_edit_blobs as blobs

    try:
        picture = blobs.read(source)
        if ai_task.task_type == ai_task.TaskType.IMAGE_PROMPT:
            _reword(ai_task, picture)
        else:
            _draw(ai_task, picture)
    except OSError:
        # A storage error names paths the row's owner has no business reading.
        logger.exception("AI image edit: storage failed: task=%s", scrub(ai_task.pk))
        _fail(ai_task, gettext("Image editing failed."))


@shared_task(
    name="ai.image_edit", priority=INTERACTIVE_PRIORITY, bind=True, max_retries=0
)
def image_edit(self, task_id: str):
    """Draw the edit of a picture, or reword the prompt that asks for it."""
    from workspace.ai.models import AITask
    from workspace.ai.services import image_edit_blobs as blobs

    try:
        with ai_task_lifecycle(task_id, log_label="Image edit") as ai_task:
            source = blobs.source_name(ai_task.pk)
            try:
                if not _may_still_edit(ai_task.owner, ai_task.input_data["file"]):
                    _fail(ai_task, gettext("This file can no longer be edited."))
                else:
                    _run(ai_task, source)
            finally:
                blobs.delete(source)
    except TaskNotPending:
        return {"status": "skipped", "reason": "not_pending"}
    except AITask.DoesNotExist:
        logger.error("Image edit task not found: %s", scrub(task_id))
        return {"status": "error", "error": "Task not found"}
    if ai_task.status == AITask.Status.FAILED:
        return {"status": "error", "error": ai_task.error}
    return {"status": "ok", "task_id": task_id}
