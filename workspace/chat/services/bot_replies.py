"""Asking the assistant of a conversation for its answer."""

import logging

from workspace.common.logging import scrub

from .conversations import conversation_bot

logger = logging.getLogger(__name__)


def trigger_bot_response(conversation_id, message, sender):
    """If the conversation includes a bot, trigger an AI response."""
    bot = conversation_bot(conversation_id, other_than=sender)
    if bot:
        # Dispatched rather than enqueued: the AITask exists from this point,
        # so a stream that reconnects while the job still waits in the queue
        # keeps showing the typing bubble the sender just raised.
        try:
            from workspace.ai.models import AITask
            from workspace.ai.services.dispatch import dispatch

            dispatch(
                owner=bot,
                task_type=AITask.TaskType.CHAT,
                input_data={
                    "conversation_id": str(conversation_id),
                    "message_id": str(message.uuid),
                },
            )
        except Exception:
            logger.exception(
                "Failed to trigger bot response for conversation=%s",
                scrub(conversation_id),
            )


def cancel_reply(conversation_id):
    """Stop the answer being written in the conversation. False when none is."""
    from django.utils import timezone

    from workspace.ai.events import GenerationFinished
    from workspace.ai.models import AITask
    from workspace.core.events import emit

    cancelled = AITask.objects.filter(
        task_type=AITask.TaskType.CHAT,
        status__in=[AITask.Status.PENDING, AITask.Status.RUNNING],
        input_data__conversation_id=str(conversation_id),
    ).update(
        status=AITask.Status.FAILED,
        error="Cancelled by user",
        completed_at=timezone.now(),
    )
    if cancelled:
        emit(GenerationFinished, {"conversation": conversation_id})
    return bool(cancelled)
