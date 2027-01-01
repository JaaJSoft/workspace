"""AITask lifecycle: the transitions every worker goes through.

A task moves PENDING -> RUNNING -> COMPLETED or FAILED, and several actors
write those transitions at once: the worker running it, a duplicate Celery
delivery of the same job, the user cancelling from the chat. Each transition
is therefore a conditional ``UPDATE`` on the status it expects, and whoever
lands first wins - :func:`claim_task` for the start, :func:`close_task` for the
end. A loser learns it from the return value and must stop, not post.

The winner announces the transition (``ai.task.started``, ``.completed``,
``.failed``), so every way a task starts or ends is told the same.
:func:`open_task` announces the row itself (``ai.task.created``).

:func:`ai_task_lifecycle` wraps both for the standard-pattern tasks
(summarize, editor_action, compose_email, classify_mail, extract). Tasks with
custom lifecycles (generate_chat_response, generate_scheduled_response,
run_agent_goal_check) call the two helpers themselves and post their result
through post_bot_message.
"""

import logging
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone, translation

from workspace.ai.models import AITask
from workspace.common.logging import scrub
from workspace.users.services.settings import get_user_language

logger = logging.getLogger(__name__)

OPEN_STATUSES = (AITask.Status.PENDING, AITask.Status.RUNNING)

# What a run records on its task besides the transition itself.
OUTCOME_FIELDS = (
    "result",
    "error",
    "model_used",
    "prompt_tokens",
    "completion_tokens",
    "generation_seconds",
    "answer_tokens",
    "answer_seconds",
    "raw_messages",
)


class TaskNotPending(Exception):
    """The task was claimed or closed before this run could claim it."""


def open_task(owner, task_type, input_data, *, running=False, started_at=None):
    """Create the task and say so.

    *running* is for the caller that runs it itself, without a queue (a
    scheduled message, a check-in on a goal): it starts as it is created.
    *started_at* is when that run began, for one that read the conversation
    before its task existed.
    """
    from workspace.ai.events import TaskCreated, TaskStarted
    from workspace.core.events import emit

    fields = {"owner": owner, "task_type": task_type, "input_data": input_data}
    if running:
        fields.update(
            status=AITask.Status.RUNNING, started_at=started_at or timezone.now()
        )
    ai_task = AITask.objects.create(**fields)
    emit(TaskCreated, ai_task)
    if running:
        emit(TaskStarted, ai_task)
    return ai_task


def claim_task(ai_task):
    """Move *ai_task* from PENDING to RUNNING; False when it was not pending.

    A redelivered job finds the row RUNNING or already closed, and a cancel
    that landed while the job waited in the queue has closed it: neither may
    run the task again.
    """
    started_at = timezone.now()
    claimed = AITask.objects.filter(pk=ai_task.pk, status=AITask.Status.PENDING).update(
        status=AITask.Status.RUNNING, started_at=started_at
    )
    if claimed:
        from workspace.ai.events import TaskStarted
        from workspace.core.events import emit

        ai_task.status = AITask.Status.RUNNING
        ai_task.started_at = started_at
        emit(TaskStarted, ai_task)
    return bool(claimed)


def close_task(ai_task, status, **values):
    """Close *ai_task* as *status*, writing *values* with it, unless it is closed.

    Returns whether this call closed it. On False the row keeps what the
    winner wrote - a user cancel, or the run a redelivery duplicated - and
    the caller must not act on its own result. The instance is updated only
    when the call wins.
    """
    values = {"status": status, "completed_at": timezone.now(), **values}
    closed = AITask.objects.filter(pk=ai_task.pk, status__in=OPEN_STATUSES).update(
        **values
    )
    if not closed:
        return False
    for field, value in values.items():
        setattr(ai_task, field, value)
    if ai_task.task_type == AITask.TaskType.CHAT:
        from workspace.ai.services.chat_generations import announce_finished

        announce_finished(ai_task)
    from workspace.ai.events import TaskCompleted, TaskFailed
    from workspace.core.events import emit

    emit(TaskFailed if status == AITask.Status.FAILED else TaskCompleted, ai_task)
    return True


@contextmanager
def ai_task_lifecycle(task_id, *, log_label):
    """Run an AITask through RUNNING -> COMPLETED/FAILED.

    Yields the loaded AITask. The caller assigns ``result``, ``model_used``,
    ``prompt_tokens``, ``completion_tokens``, ``raw_messages`` etc. on the
    yielded instance; the transition happens on context exit, and writes
    the :data:`OUTCOME_FIELDS` alone.

    Raises :class:`TaskNotPending` on entry, before the body runs, when the
    task is not PENDING any more: a duplicate delivery of a job that already
    ran must not run it twice.

    On exception inside the with-block, the AITask is moved to FAILED with
    ``error`` set to ``str(e)``, the exception is logged, then re-raised so
    the caller can convert it to its own response shape.

    The body runs in the owner's language: ``result`` and ``error`` are shown
    to them later, and a worker has no language of its own.

    Caller is responsible for catching ``AITask.DoesNotExist`` and
    ``TaskNotPending`` outside the with-block (the helper has no opinion on
    the response format used to signal them).

    Example:
        try:
            with ai_task_lifecycle(task_id, log_label='Editor action') as ai_task:
                result = run_prompt(build_messages(ai_task.input_data))
                record_prompt_run(ai_task, result)
            return {'status': 'ok', 'task_id': task_id}
        except AITask.DoesNotExist:
            return {'status': 'error', 'error': 'Task not found'}
        except TaskNotPending:
            return {'status': 'skipped', 'reason': 'not_pending'}
    """
    ai_task = AITask.objects.get(pk=task_id)
    if not claim_task(ai_task):
        logger.info(
            "%s skipped, task no longer pending: task=%s", log_label, scrub(task_id)
        )
        raise TaskNotPending(task_id)

    try:
        with translation.override(get_user_language(ai_task.owner)):
            yield ai_task
    except Exception as e:
        logger.exception("%s failed: task=%s", log_label, scrub(task_id))
        # What the body recorded before failing stays: the raw reply of a
        # malformed answer is what explains the error.
        outcome = {field: getattr(ai_task, field) for field in OUTCOME_FIELDS}
        outcome["error"] = str(e)
        close_task(ai_task, AITask.Status.FAILED, **outcome)
        raise
    else:
        # If the body explicitly set FAILED for an in-band validation
        # error (e.g. unknown action), respect that. Otherwise mark
        # COMPLETED.
        status = (
            AITask.Status.FAILED
            if ai_task.status == AITask.Status.FAILED
            else AITask.Status.COMPLETED
        )
        outcome = {field: getattr(ai_task, field) for field in OUTCOME_FIELDS}
        close_task(ai_task, status, **outcome)


def stale_running_cutoff():
    """Tasks RUNNING since before this instant have lost their worker: no run
    outlives ``CELERY_TASK_TIME_LIMIT``."""
    return timezone.now() - 2 * timedelta(seconds=settings.CELERY_TASK_TIME_LIMIT)


def close_stale_tasks():
    """Fail the RUNNING tasks whose worker died (OOM, kill -9) without closing
    them. Returns how many were closed."""
    cutoff = stale_running_cutoff()
    stale = (
        AITask.objects.filter(status=AITask.Status.RUNNING)
        # A row set RUNNING by migration 0027 was never stamped when claimed.
        .filter(
            Q(started_at__lt=cutoff) | Q(started_at__isnull=True, created_at__lt=cutoff)
        )
        # What closing a task and announcing it read, and nothing heavier.
        .select_related("owner")
        .defer("raw_messages")
    )
    closed = 0
    for ai_task in stale:
        closed += close_task(
            ai_task, AITask.Status.FAILED, error="Stopped: the worker never finished."
        )
    return closed


def record_prompt_run(ai_task, result):
    """Write what a one-shot prompt came to on its AITask: the text, its cost,
    and the conversation, for whoever reads the row later."""
    from workspace.ai.services.llm import messages_for_storage, usage_fields

    ai_task.result = result.output
    for column, value in usage_fields(result.response, result.usage).items():
        setattr(ai_task, column, value)
    ai_task.raw_messages = {"messages": messages_for_storage(result.all_messages())}


def keep_refused_effort(ai_task, run):
    """Record that the model turned down the reasoning effort *run* asked for."""
    if run.effort_refused:
        ai_task.input_data = {**ai_task.input_data, "effort_refused": True}
        ai_task.save(update_fields=["input_data"])


def failed_task_count(since):
    """Number of tasks that failed since *since*.

    Filters on ``completed_at`` (stamped when the task turns FAILED), not
    ``created_at``: a long-queued task that fails today is today's failure.
    """
    return AITask.objects.filter(
        status=AITask.Status.FAILED, completed_at__gte=since
    ).count()


def announce_deleted(ai_task):
    """Say that *ai_task* is gone, to those who could read it.

    A task has no service that deletes it: the nightly purge and the admin
    both delete rows, and the receiver of the deletion calls this.
    """
    from workspace.ai.events import TaskDeleted, task_readers
    from workspace.core.events import emit

    emit(
        TaskDeleted,
        # Its identifier is taken off the instance once the deletion ends,
        # before the event is built.
        {"uuid": ai_task.pk},
        to=task_readers(ai_task.owner_id, ai_task.task_type),
    )
