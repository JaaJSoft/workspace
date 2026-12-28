"""Celery housekeeping tasks for the AI module."""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from workspace.common.task_priority import BACKGROUND_PRIORITY

logger = logging.getLogger(__name__)

IMAGE_RETENTION = timedelta(days=1)


@shared_task(
    name="ai.purge_ai_tasks", priority=BACKGROUND_PRIORITY, bind=True, max_retries=0
)
def purge_ai_tasks(self):
    """Delete terminal AI tasks (COMPLETED/FAILED) older than
    ``AI_TASK_RETENTION_DAYS``. Image edits keep their pictures in storage and
    go after a day, those no worker ever took included.

    Filters on status + ``completed_at`` rather than ``created_at`` so a
    long-running RUNNING task or a queued PENDING task can never be
    deleted in flight just because it was created a long time ago. The one
    exception is an image edit still PENDING after ``IMAGE_RETENTION``: its
    job is taken as lost.
    """
    from workspace.ai.models import AITask
    from workspace.ai.services.image_edit_blobs import sweep_orphans

    retention_days = getattr(settings, "AI_TASK_RETENTION_DAYS", 90)
    now = timezone.now()
    cutoff = now - timedelta(days=retention_days)

    terminal_statuses = (AITask.Status.COMPLETED, AITask.Status.FAILED)
    images = Q(task_type__in=(AITask.TaskType.IMAGE_EDIT, AITask.TaskType.IMAGE_PROMPT))
    image_cutoff = now - IMAGE_RETENTION
    ended = Q(completed_at__lte=cutoff) | (images & Q(completed_at__lte=image_cutoff))
    # A job lost on its way to the queue stays PENDING, its picture with it.
    # Closed first, in one conditional write: a worker that claims it keeps it.
    # Dated at image_cutoff, not now, for this very run to delete it.
    AITask.objects.filter(
        images, status=AITask.Status.PENDING, created_at__lte=image_cutoff
    ).update(status=AITask.Status.FAILED, completed_at=image_cutoff)
    qs = AITask.objects.filter(ended, status__in=terminal_statuses)
    # Nothing has a cascade FK pointing at AITask, so the per-model count
    # from delete() is exactly the number of tasks removed - no need for a
    # separate count() pass beforehand.
    # Each row is loaded to be announced (signals.handle_task_deleted): with
    # the two columns that takes, never the conversation it stored.
    _, deleted_by_model = qs.only("owner_id", "task_type").delete()
    count = deleted_by_model.get("ai.AITask", 0)
    swept = sweep_orphans()
    if swept:
        logger.info("AI task purge: removing the pictures of %d gone tasks", swept)

    if not count:
        logger.info("AI task purge: nothing to delete.")
        return {"deleted": 0, "retention_days": retention_days}

    logger.info(
        "AI task purge: deleted %d tasks (retention %d days, image retention %d days)",
        count,
        retention_days,
        IMAGE_RETENTION.days,
    )
    return {"deleted": count, "retention_days": retention_days}


@shared_task(
    name="ai.close_stale_tasks",
    priority=BACKGROUND_PRIORITY,
    bind=True,
    max_retries=0,
)
def close_stale_tasks(self):
    """Fail the RUNNING tasks a dead worker left open, so the purge can take
    them in time."""
    from workspace.ai.services.ai_task import close_stale_tasks as close_stale

    closed = close_stale()
    if closed:
        logger.warning("Closed %d AI tasks whose worker never finished", closed)
    return {"closed": closed}
