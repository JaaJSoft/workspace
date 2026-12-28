"""Single entry point to create an AITask and trigger its Celery worker.

Never call ``AITask.objects.create()`` from application code directly:
go through :func:`dispatch`, or through ``ai_task.open_task`` for a task its
caller runs itself. Creating the row and enqueuing the worker
in one place guarantees the two stay in sync (a row without a worker
hangs forever in ``PENDING``; a worker call with no row throws inside
``ai_task_lifecycle``), and keeps the task_type -> worker mapping in a
single spot so adding a new AI feature is one entry instead of a grep
across views.
"""

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.translation import gettext

from workspace.ai.models import AITask
from workspace.ai.services.ai_task import close_task, open_task
from workspace.ai.services.chat_generations import announce_started
from workspace.common.logging import scrub

logger = logging.getLogger(__name__)


def dispatch(
    *,
    owner,
    task_type: str,
    input_data: dict | None = None,
    check=None,
    priority: int | None = None,
    prepare=None,
) -> AITask:
    """Create an AITask row and enqueue the matching Celery worker.

    Raises ``ValueError`` if ``task_type`` has no mapped worker. Gating
    on ``is_ai_enabled()`` and per-user settings is the caller's job:
    contexts differ (auto-sync respects the user setting, a manual
    admin trigger may bypass it).

    *check*, when given, is called with *owner* under a lock on the owner,
    in the transaction that creates the row, and raises to refuse the task:
    two requests of one person pass it one after the other, the second
    seeing the row the first created. The worker is enqueued after that
    transaction, so it never looks for a row not yet committed.

    *prepare*, when given, is called with the row before the worker is
    enqueued, for what the worker reads besides it (a picture in storage).

    *priority* overrides the worker's own, for a caller nobody waits on.
    """
    with transaction.atomic():
        if check is not None:
            get_user_model().objects.select_for_update().filter(pk=owner.pk).first()
            check(owner)
        ai_task = open_task(owner, task_type, input_data or {})
    if task_type == AITask.TaskType.CHAT:
        announce_started(ai_task)
    if prepare is not None:
        try:
            prepare(ai_task)
        except Exception:
            # A storage error names paths the row's owner has no business
            # reading.
            logger.exception("AI task preparation failed: task=%s", scrub(ai_task.pk))
            close_task(
                ai_task,
                AITask.Status.FAILED,
                error=gettext("The task could not be prepared."),
            )
            raise
    try:
        _enqueue_worker(ai_task, priority)
    except Exception as exc:
        # No worker will ever close this row: left PENDING, it would read as
        # work under way (a chat keeps its typing bubble up for it). Unless
        # the worker ran inline (eager mode) and closed it with its own error.
        close_task(
            ai_task,
            AITask.Status.FAILED,
            error=f"Could not enqueue the worker: {exc}",
        )
        raise
    return ai_task


def _enqueue_worker(ai_task: AITask, priority: int | None = None) -> None:
    # Imports live inside the function to avoid an import cycle:
    # ``workspace.ai.tasks`` imports from ``workspace.ai.services``
    # (e.g. ``ai_task_lifecycle``), so importing tasks at module
    # load time would form a loop.
    from workspace.ai.tasks.calendar import extract_from_mail_messages
    from workspace.ai.tasks.chat import generate_chat_response
    from workspace.ai.tasks.editor import editor_action
    from workspace.ai.tasks.images import image_edit
    from workspace.ai.tasks.mail import (
        classify_mail_messages,
        compose_email,
        summarize,
    )

    mapping = {
        AITask.TaskType.CHAT: generate_chat_response,
        AITask.TaskType.SUMMARIZE: summarize,
        AITask.TaskType.COMPOSE: compose_email,
        AITask.TaskType.REPLY: compose_email,
        AITask.TaskType.CLASSIFY: classify_mail_messages,
        AITask.TaskType.EDITOR: editor_action,
        AITask.TaskType.EXTRACT: extract_from_mail_messages,
        AITask.TaskType.IMAGE_EDIT: image_edit,
        AITask.TaskType.IMAGE_PROMPT: image_edit,
    }
    worker = mapping.get(ai_task.task_type)
    if worker is None:
        raise ValueError(
            f"No Celery worker mapped for AITask.task_type={ai_task.task_type!r}"
        )
    if priority is None:
        worker.delay(str(ai_task.uuid))
    else:
        worker.apply_async(args=[str(ai_task.uuid)], priority=priority)
