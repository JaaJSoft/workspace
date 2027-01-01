"""Chat-related AI Celery tasks (bot response, summary, auto-title).

The summary task body lives in ``services/chat_summary.py`` because that
module also exposes ``maybe_dispatch_summary_update``, used by both the
chat-response and scheduled-response pipelines. The other two tasks are
single-caller and live here directly.
"""

import logging
from functools import partial

from celery import shared_task
from django.conf import settings

from workspace.ai.prompts.base import prompt
from workspace.ai.services.ai_task import (
    claim_task,
    close_task,
    keep_refused_effort,
)
from workspace.ai.services.bot_access import run_refusal
from workspace.ai.services.bot_runs import StopReason, run_bot
from workspace.ai.services.chat_summary import maybe_dispatch_summary_update
from workspace.ai.services.conversation_history import (
    answered_by_another_reply,
    build_conversation_history,
    messages_to_answer,
    repeats_history,
    reply_run_note,
)
from workspace.ai.services.llm import run_prompt
from workspace.ai.services.responses import (
    handle_generation_error,
    post_bot_message,
    timed_out_body,
)
from workspace.common.logging import scrub
from workspace.common.task_locks import task_lock
from workspace.common.task_priority import (
    INTERACTIVE_PRIORITY,
    LOW_PRIORITY,
    NORMAL_PRIORITY,
)

logger = logging.getLogger(__name__)


@shared_task(
    name="ai.generate_chat_response",
    priority=INTERACTIVE_PRIORITY,
    bind=True,
    max_retries=0,
)
def generate_chat_response(self, ai_task_id: str):
    """Generate the bot reply that the PENDING AITask *ai_task_id* stands for.

    The row is created at dispatch, owned by the bot, with the conversation
    and the triggering message in ``input_data``. The run has one auto-retry
    on empty response, then posts the bot message via ``post_bot_message``.
    Failures route to ``handle_generation_error``.
    """
    from workspace.ai.models import AITask, BotProfile
    from workspace.ai.prompts.chat import build_chat_messages
    from workspace.chat.models import Conversation, Message

    ai_task = AITask.objects.select_related("owner").filter(pk=ai_task_id).first()
    if ai_task is None:
        logger.error("Bot response failed: AITask %s not found", scrub(ai_task_id))
        return {"status": "error", "error": "Not found"}

    if not claim_task(ai_task):
        logger.info("Bot response skipped, task no longer pending: task=%s", ai_task.pk)
        return {"status": "cancelled"}

    conversation_id = ai_task.input_data.get("conversation_id")
    message_id = ai_task.input_data.get("message_id")
    bot_user = ai_task.owner

    try:
        bot_profile = BotProfile.objects.get(user=bot_user)
        conversation = Conversation.objects.get(pk=conversation_id)
    except BotProfile.DoesNotExist, Conversation.DoesNotExist:
        logger.error(
            "Bot response failed: conversation=%s bot=%s not found",
            scrub(conversation_id),
            bot_user.pk,
        )
        _close_without_reply(ai_task, "Not found")
        return {"status": "error", "error": "Not found"}

    trigger_message = (
        Message.objects.filter(pk=message_id).select_related("author").first()
    )
    human_user = trigger_message.author if trigger_message else None

    # Access may have been revoked after the DM or group was set up, and the
    # run below reads the sender's private data. Refused quietly: an error
    # reply would invite a retry that cannot succeed.
    refusal = run_refusal(bot_profile, human_user, conversation.pk)
    if refusal:
        logger.info(
            "Bot response refused (%s): conversation=%s bot=%s",
            refusal,
            scrub(conversation_id),
            bot_user.pk,
        )
        _close_without_reply(ai_task, f"Refused: {refusal}")
        return {"status": "skipped", "reason": refusal}

    if trigger_message.deleted_at is not None:
        _close_unanswered(ai_task)
        return {"status": "skipped", "reason": "message_deleted"}

    try:
        replaces = ai_task.input_data.get("replaces")
        history = build_conversation_history(
            conversation_id, bot_profile, human_user, without=replaces
        )

        # Asked again, the bot answers again, whatever it wrote before.
        if not replaces and answered_by_another_reply(
            history.window, message_id, bot_user.id
        ):
            _close_unanswered(ai_task)
            return {"status": "skipped", "reason": "already_answered"}

        # Kept for the replies asked for the other messages this one answers.
        ai_task.input_data = {
            **ai_task.input_data,
            "answers": messages_to_answer(history.window, message_id),
        }
        ai_task.save(update_fields=["input_data"])

        bot_name = bot_user.get_full_name() or bot_user.username

        messages = build_chat_messages(
            bot_profile.system_prompt,
            history.messages,
            bot_name=bot_name,
            user=human_user,
            bot=bot_user,
            summary=history.summary,
            situation=reply_run_note(history.window, message_id, bot_user.id),
        )

        def cancelled_by_user():
            ai_task.refresh_from_db(fields=["status"])
            return ai_task.status == AITask.Status.FAILED

        run = run_bot(
            bot_profile,
            human_user,
            bot_user,
            conversation_id,
            messages,
            is_cancelled=cancelled_by_user,
            reasoning_effort=ai_task.input_data.get("reasoning_effort"),
            is_repeat=partial(repeats_history, history.window, bot_user.id),
        )

        if run.stop is StopReason.CANCELLED or cancelled_by_user():
            logger.info(
                "Bot response cancelled: conversation=%s", scrub(conversation_id)
            )
            return {"status": "cancelled"}

        keep_refused_effort(ai_task, run)

        body = None
        if run.stop is StopReason.TIMED_OUT:
            body = timed_out_body(human_user)
            # Saying the work stopped answers nothing: the messages still wait.
            ai_task.input_data = {**ai_task.input_data, "answers": []}
            ai_task.save(update_fields=["input_data"])
        posted = post_bot_message(conversation, bot_user, run, ai_task, body=body)
        if posted is None:
            logger.info(
                "Bot response cancelled: conversation=%s", scrub(conversation_id)
            )
            return {"status": "cancelled"}
        body, bot_message = posted

        # Auto-generate title if the conversation doesn't have one yet. A
        # temporary one gets it once kept, which may be while this ran.
        if Conversation.objects.filter(
            pk=conversation.pk, title="", is_temporary=False
        ).exists():
            msg_count = Message.objects.filter(
                conversation_id=conversation_id,
                deleted_at__isnull=True,
            ).count()
            if msg_count >= 2:
                generate_conversation_title.delay(str(conversation_id))

        maybe_dispatch_summary_update(conversation_id, history.summary)

        logger.info(
            "Bot response generated: conversation=%s tokens=%s+%s",
            scrub(conversation_id),
            run.usage.input_tokens,
            run.usage.output_tokens,
        )
        return {"status": "ok", "message_id": str(bot_message.uuid)}

    except Exception as e:
        logger.exception("Bot response failed: conversation=%s", scrub(conversation_id))
        handle_generation_error(
            conversation, bot_user, ai_task, e, human_user=human_user
        )
        return {"status": "error", "error": str(e)}


def _close_without_reply(ai_task, reason):
    """End a run that posts nothing, so the chat stops showing it as under way."""
    close_task(ai_task, ai_task.Status.FAILED, error=reason)


def _close_unanswered(ai_task):
    """End a run whose message no longer waits for an answer: nothing failed."""
    close_task(ai_task, ai_task.Status.COMPLETED, result="[SKIP]")


@shared_task(
    name="ai.update_conversation_summary",
    priority=LOW_PRIORITY,
    bind=True,
    max_retries=0,
)
def update_conversation_summary(self, conversation_id: str):
    """Update the rolling summary for a bot conversation."""
    from workspace.ai.services.chat_summary import update_summary

    return update_summary(conversation_id)


@shared_task(
    name="ai.generate_conversation_title",
    priority=NORMAL_PRIORITY,
    bind=True,
    max_retries=0,
)
def generate_conversation_title(self, conversation_id: str, force: bool = False):
    """Generate a short title for *conversation_id* based on its first messages.

    No-op if the conversation already has a title (unless *force* is set,
    for user-requested regeneration) or has no messages yet. Uses the small
    model with a tight system prompt to get a single-line title back.

    A conversation kept while its assistant replies is asked a title for
    twice, by what kept it and by the reply: only one of the two writes it.
    """
    if force:
        return _write_title(conversation_id, force=True)
    with task_lock(f"ai:conversation-title:{conversation_id}", 300) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "already being written"}
        return _write_title(conversation_id)


def _write_title(conversation_id, force=False):
    from workspace.chat.models import Conversation, Message
    from workspace.chat.services.conversations import set_generated_title

    try:
        conversation = Conversation.objects.get(pk=conversation_id)
    except Conversation.DoesNotExist:
        return {"status": "error", "error": "Conversation not found"}

    if conversation.title and not force:
        return {"status": "skipped", "reason": "already has title"}

    messages = list(
        Message.objects.filter(
            conversation_id=conversation_id,
            deleted_at__isnull=True,
        )
        .order_by("created_at")
        .values_list("body", flat=True)[:6]
    )
    if not messages:
        return {"status": "skipped", "reason": "no messages"}

    excerpt = "\n".join(m for m in messages if m)

    try:
        result = run_prompt(
            prompt(
                "Generate a short title (max 6 words) for this conversation. "
                "Reply with ONLY the title, no quotes, no punctuation at the end.",
                excerpt,
            ),
            model=settings.AI_SMALL_MODEL or settings.AI_MODEL,
            max_tokens=2048,
        )
        title = result.output.strip().strip("\"'")
        if title:
            set_generated_title(conversation, title[:255])
        return {"status": "ok", "title": title}
    except Exception as e:
        logger.exception(
            "Title generation failed: conversation=%s", scrub(conversation_id)
        )
        return {"status": "error", "error": str(e)}
