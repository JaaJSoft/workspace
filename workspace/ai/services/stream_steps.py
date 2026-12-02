"""Showing a bot at work: the tools it runs while it writes a reply.

While a bot response is being generated in a Celery worker, each tool
execution is announced (icon + label + detail) to every active member of the
conversation, and so is its end: a round runs independent tools together, so
which ones are still in flight cannot be read off the order they started in.

Nothing here is durable - a lost step only means the progress label lags
until the next one (or the final message) arrives, so failures must never
abort the generation they report on.
"""

import json
import logging

from workspace.ai.events import ToolCallFinished, ToolCallStarted
from workspace.chat.services.tool_calls import display_args
from workspace.core.events import emit

logger = logging.getLogger(__name__)

# How far back a page that just loaded is shown the steps of a generation
# under way.
STEP_REPLAY_SECONDS = 120

# Detail strings come from LLM-generated tool arguments; keep them short.
MAX_DETAIL_LEN = 200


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
        from django.template.loader import render_to_string

        from workspace.ai.tool_registry import tool_registry

        name = tool_call.tool_name
        badge = tool_registry.get_badge(name)
        raw_args = tool_call.args_as_json_str()
        try:
            parsed = json.loads(raw_args) if raw_args else {}
        except json.JSONDecodeError, TypeError:
            parsed = None
        detail = (
            tool_registry.get_detail(name, parsed) if isinstance(parsed, dict) else ""
        )
        # Render the final message's tool timeline row itself (auto-escaped
        # there and here), so a live step is that row minus the result the
        # tool has not produced yet, and a tool's presentation has one source
        # of truth. Both tenses ship in the row: it outlives the call it
        # announces, and the completion that turns it into a done row carries
        # no HTML, so the cached markup is never re-rendered.
        html = render_to_string(
            "chat/ui/partials/_tool_call_row.html",
            {
                "call": {
                    "icon": badge["icon"],
                    "label": badge["label"],
                    "running_label": badge["running_label"],
                    "detail": str(detail)[:MAX_DETAIL_LEN],
                    "args": display_args(parsed),
                    "args_raw": raw_args if parsed is None else "",
                }
            },
        )
        emit(
            ToolCallStarted,
            {
                "uuid": tool_call.tool_call_id,
                "conversation": conversation_id,
                "html": html,
            },
            to=recipient_ids,
        )
    except Exception:
        logger.exception("Failed to push bot step event")


def notify_tool_step_done(recipient_ids, conversation_id, tool_call):
    """Tell every recipient that *tool_call* has returned.

    Which row reads as running cannot be deduced from the order steps
    arrive in: a round dispatches independent calls together, so several
    are in flight at once and they finish in any order. The row carries
    both tenses already, so ending one is naming it - no HTML to re-render.

    Never raises, for the same reason as :func:`notify_tool_step`: a step
    lost to a broken cache only leaves a row spinning until the reply
    lands.
    """
    if not recipient_ids:
        return
    try:
        emit(
            ToolCallFinished,
            {"uuid": tool_call.tool_call_id, "conversation": conversation_id},
            to=recipient_ids,
        )
    except Exception:
        logger.exception("Failed to push bot step completion")
