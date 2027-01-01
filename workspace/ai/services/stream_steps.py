"""Showing a bot at work: the tools it runs while it writes a reply.

While a bot response is being generated in a Celery worker, each tool
execution is announced (the tool and its arguments) to every active member of
the conversation, and so is its end: a round runs independent tools together,
so which ones are still in flight cannot be read off the order they started in.
Each round is announced too, as the status line of the reply.

Nothing here is durable - a lost step only means the progress label lags
until the next one (or the final message) arrives, so failures must never
abort the generation they report on.
"""

import logging

from workspace.ai.events import GenerationProgressed, ToolCallFinished, ToolCallStarted
from workspace.ai.tool_registry import ToolOutcome
from workspace.core.events import emit

logger = logging.getLogger(__name__)

# How far back a page that just loaded is shown the steps of a generation
# under way.
STEP_REPLAY_SECONDS = 120

# A status line, not a transcript: the reasoning of a round runs to pages.
STATUS_MAX_CHARS = 300


def step_recipients(conversation_id, bot_user):
    """Return user ids of active members of *conversation_id*, minus the bot."""
    from workspace.chat.models import ConversationMember

    return list(
        ConversationMember.objects.filter(
            conversation_id=conversation_id,
            left_at__isnull=True,
        )
        .exclude(user=bot_user)
        .values_list("user_id", flat=True)
    )


def notify_tool_step(recipient_ids, conversation_id, tool_call):
    """Push a "bot is running <tool>" step to every recipient's stream.

    Never raises: a broken cache/Redis or malformed tool arguments must
    not take down the response generation.
    """
    if not recipient_ids:
        return
    try:
        # The facts alone: a page draws the row itself (<ai-tool-call>),
        # the same one the timeline of the finished reply is made of.
        emit(
            ToolCallStarted,
            {
                "uuid": tool_call.tool_call_id,
                "conversation": conversation_id,
                "tool": tool_call.tool_name,
                "arguments": tool_call.args_as_json_str() or "",
            },
            to=recipient_ids,
        )
    except Exception:
        logger.exception("Failed to push bot step event")


def notify_tool_step_done(
    recipient_ids, conversation_id, tool_call, outcome=ToolOutcome.DONE
):
    """Tell every recipient that *tool_call* has returned, and its *outcome*.

    Which row reads as running cannot be deduced from the order steps
    arrive in: a round dispatches independent calls together, so several
    are in flight at once and they finish in any order. Ending one is
    naming it.

    Never raises, for the same reason as :func:`notify_tool_step`: a step
    lost to a broken cache only leaves a row spinning until the reply
    lands.
    """
    if not recipient_ids:
        return
    try:
        emit(
            ToolCallFinished,
            {
                "uuid": tool_call.tool_call_id,
                "conversation": conversation_id,
                "outcome": outcome.value,
            },
            to=recipient_ids,
        )
    except Exception:
        logger.exception("Failed to push bot step completion")


def status_text(text, *, tail=False):
    """*text* cut to a status line: its start, or with *tail* its end.

    Reasoning ends on what the model is about to do, so it is its end that
    says what the round is for.
    """
    text = " ".join(text.split())
    if len(text) <= STATUS_MAX_CHARS:
        return text
    if tail:
        return "…" + text[-(STATUS_MAX_CHARS - 1) :].lstrip()
    return text[: STATUS_MAX_CHARS - 1].rstrip() + "…"


def notify_round(recipient_ids, conversation_id, round_number, started, response):
    """Tell every recipient that the reply starts round *round_number*.

    *response* is the model's reply that asks for the round's tools. Never
    raises, for the same reason as :func:`notify_tool_step`.
    """
    if not recipient_ids:
        return
    try:
        emit(
            GenerationProgressed,
            {
                "conversation": conversation_id,
                "round": round_number,
                "started": started,
                "text": status_text(response.text or ""),
                "thinking": status_text(response.thinking or "", tail=True),
            },
            to=recipient_ids,
        )
    except Exception:
        logger.exception("Failed to push bot round")
