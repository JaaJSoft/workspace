"""Asking the assistant of a conversation for its answer."""

import logging

from workspace.common.logging import scrub

from .conversations import conversation_bot

logger = logging.getLogger(__name__)


def trigger_bot_response(
    conversation_id, message, sender, *, replaces=None, reasoning_effort=None
):
    """If the conversation includes a bot, trigger an AI response.

    Returns whether an answer is on its way.

    *replaces* names the reply the sender wants another one in place of: the
    bot then writes as if it had never sent it, even where a reply it already
    wrote covers *message*.
    *reasoning_effort* is how long it may think: what the sender keeps in Chat
    when None (see ``effort_for``).
    """
    bot = conversation_bot(conversation_id, other_than=sender)
    if bot:
        # Dispatched rather than enqueued: the AITask exists from this point,
        # so a stream that reconnects while the job still waits in the queue
        # keeps showing the typing bubble the sender just raised.
        try:
            from workspace.ai.models import AITask
            from workspace.ai.services.dispatch import dispatch
            from workspace.ai.services.reasoning import effort_for

            effort = effort_for(sender, reasoning_effort)
            dispatch(
                owner=bot,
                task_type=AITask.TaskType.CHAT,
                input_data={
                    "conversation_id": str(conversation_id),
                    "message_id": str(message.uuid),
                    **({"replaces": str(replaces)} if replaces else {}),
                    **({"reasoning_effort": effort} if effort else {}),
                },
            )
        except Exception:
            logger.exception(
                "Failed to trigger bot response for conversation=%s",
                scrub(conversation_id),
            )
        else:
            return True
    return False


def cancel_reply(conversation_id):
    """Stop the answer being written in the conversation. False when none is."""
    from workspace.ai.models import AITask
    from workspace.ai.services.ai_task import OPEN_STATUSES, close_task

    under_way = AITask.objects.filter(
        task_type=AITask.TaskType.CHAT,
        status__in=OPEN_STATUSES,
        input_data__conversation_id=str(conversation_id),
    ).select_related("owner")
    # Closing the last of them tells the conversation that no reply is being
    # written any more.
    cancelled = [
        ai_task
        for ai_task in under_way
        if close_task(ai_task, AITask.Status.FAILED, error="Cancelled by user")
    ]
    return bool(cancelled)
