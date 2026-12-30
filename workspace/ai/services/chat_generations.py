"""Which bot replies are under way, as the chat UI should see them."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from workspace.ai.events import GenerationFinished, GenerationStarted
from workspace.ai.models import AITask
from workspace.core.events import emit


def _conversation_of(ai_task):
    return (ai_task.input_data or {}).get("conversation_id")


def announce_started(ai_task):
    """Tell the conversation that the reply *ai_task* stands for is under way."""
    conversation = _conversation_of(ai_task)
    if conversation:
        emit(GenerationStarted, {"conversation": conversation}, actor=ai_task.owner)


def announce_finished(ai_task):
    """Tell the conversation that *ai_task* is over, unless another reply is
    still being written there."""
    conversation = _conversation_of(ai_task)
    if not conversation:
        return
    if active_chat_tasks().filter(input_data__conversation_id=conversation).exists():
        return
    emit(
        GenerationFinished,
        {
            "conversation": conversation,
            "message": ai_task.input_data.get("message_id"),
        },
        actor=ai_task.owner,
    )


def active_chat_tasks():
    """Chat AITasks still queued or running.

    A row only leaves these states when its worker closes it, so a worker
    killed at its hard time limit, or a queue message lost by the broker,
    would otherwise read as generating forever - and the chat keeps its
    typing bubble up and its composer locked for as long as that lasts.
    Nothing outlives ``CELERY_TASK_TIME_LIMIT`` counted from the dispatch,
    which is also an upper bound on any genuine run.
    """
    cutoff = timezone.now() - timedelta(seconds=settings.CELERY_TASK_TIME_LIMIT)
    return AITask.objects.filter(
        task_type=AITask.TaskType.CHAT,
        status__in=[AITask.Status.PENDING, AITask.Status.RUNNING],
        created_at__gte=cutoff,
    )
