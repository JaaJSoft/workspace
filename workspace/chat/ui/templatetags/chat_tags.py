import json

from django import template

from workspace.ai.services.reasoning import DEFAULT_EFFORT, ReasoningEffort
from workspace.chat.services.call_labels import call_duration_label
from workspace.chat.services.interactions import question_to_show
from workspace.chat.services.person_section import person_conversations
from workspace.chat.services.rendering import DIAGRAM_LANGUAGE
from workspace.chat.services.system_messages import (
    MEMBER_ADDED,
    MEMBER_LEFT,
    MEMBER_REMOVED,
    RENAMED,
    ROLE_CHANGED,
    system_message_label,
)
from workspace.core.module_registry import registry as module_registry

register = template.Library()

register.filter(question_to_show)

_SYSTEM_ICONS = {
    MEMBER_ADDED: "user-plus",
    MEMBER_REMOVED: "user-minus",
    MEMBER_LEFT: "log-out",
    ROLE_CHANGED: "shield",
    RENAMED: "pencil",
}


@register.filter
def call_duration(tool_data):
    """A call system message's duration, in the reader's language."""
    if not isinstance(tool_data, dict):
        return ""
    return call_duration_label(tool_data)


@register.simple_tag
def diagram_language():
    """The language of a code block the chat draws as a diagram."""
    return DIAGRAM_LANGUAGE


@register.simple_tag
def conversations_with_person(user, person):
    """The conversations *user* shares with a contact, for the People page."""
    return person_conversations(user, person)


@register.simple_tag
def tool_badges():
    """How each tool a bot can run is shown, by name, for a page that is
    told a call by the name of its tool alone."""
    from workspace.ai.tool_registry import tool_registry

    return tool_registry.badges()


@register.simple_tag
def chat_module_color():
    """The hue of the module, for a piece of it shown on another's page."""
    return module_registry.get("chat").color


@register.simple_tag
def reasoning_efforts():
    """The levels the composer's slider goes through, in order, and which one
    it starts on."""
    return [
        {
            "value": value,
            "label": str(label),
            "is_default": value == DEFAULT_EFFORT,
        }
        for value, label in ReasoningEffort.choices
    ]


@register.filter
def system_label(tool_data):
    """What the line of a group change says, in the reader's language."""
    return system_message_label(tool_data)


@register.filter
def system_icon(tool_data):
    """The icon of a system line, by the kind of what it tells."""
    kind = tool_data.get("type") if isinstance(tool_data, dict) else None
    return _SYSTEM_ICONS.get(kind, "info")


@register.filter
def shell_attachment_data(message):
    """Attachment payload for the <chat-message-group> shell element.

    Rendered with |json_script inside the bubble child of message_group.html;
    the shell builds the media mosaic and file chips from it client-side.
    Audio attachments are absent on purpose: they render server-side as
    chatAudioPlayer components and ride along as data-part="audio" children.
    """
    return {
        "media": [
            {
                "uuid": str(a.uuid),
                "name": a.original_name,
                "type": a.type,
                "is_image": a.is_image,
            }
            for a in message.media_attachments
        ],
        "files": [
            {
                "uuid": str(a.uuid),
                "name": a.original_name,
                "type": a.type,
                "size": a.size,
            }
            for a in message.file_attachments
        ],
    }


@register.inclusion_tag("chat/ui/partials/_read_receipt.html")
def render_read_receipt(message, conversation_kind):
    """Render read receipt indicator for own messages."""
    read_count = getattr(message, "read_count", None)
    if read_count is None:
        return {"show": False}

    return {
        "show": True,
        "read_count": read_count,
        "total_recipients": message.total_recipients,
        "all_read": message.all_read,
        "is_dm": conversation_kind == "dm",
        "message_uuid": message.uuid,
        "conversation_uuid": message.conversation_id,
    }


@register.inclusion_tag("chat/ui/partials/_reaction_picker.html")
def render_reaction_picker(message, current_user, quick_emojis):
    """Quick-reaction emojis for the hover toolbar, each flagged with whether
    the current user already reacted with it so the picker shows it as selected.

    `quick_emojis` is the per-user list computed once per render by the view
    (see workspace.chat.services.reactions.quick_reactions_for); this tag only
    adds the per-message has_mine flag.

    Like render_reactions, callers MUST `prefetch_related('reactions__user')`
    on the message queryset, otherwise iterating `message.reactions.all()` hits
    the DB once per message. message_group.html relies on this: it is rendered
    from `conversation_messages_view`, whose queryset already prefetches
    `reactions__user`.
    """
    mine = {r.emoji for r in message.reactions.all() if r.user_id == current_user.id}
    return {
        "message_uuid": message.uuid,
        "quick_reactions": [{"emoji": e, "has_mine": e in mine} for e in quick_emojis],
    }


@register.inclusion_tag("chat/ui/partials/_reactions.html")
def render_reactions(message, current_user):
    """Group reactions by emoji and check if current user reacted.

    Callers MUST `prefetch_related('reactions__user')` on the message
    queryset, otherwise iterating reactions hits the DB once per row to
    resolve `r.user.username`. The two main view sites (chat
    `conversation_messages_view` and the SSE provider) already do this.
    """
    reactions = list(message.reactions.all())
    if not reactions:
        return {"groups": [], "message_uuid": message.uuid}

    emoji_map = {}
    for r in reactions:
        if r.emoji not in emoji_map:
            emoji_map[r.emoji] = {
                "emoji": r.emoji,
                "count": 0,
                "users": [],
                "has_mine": False,
            }
        emoji_map[r.emoji]["count"] += 1
        emoji_map[r.emoji]["users"].append(r.user.username)
        if r.user_id == current_user.id:
            emoji_map[r.emoji]["has_mine"] = True

    return {
        "groups": list(emoji_map.values()),
        "message_uuid": message.uuid,
    }


def _pretty_result(content):
    """Pretty-print JSON tool results; leave plain text (incl. truncated JSON) as-is."""
    if not content:
        return ""
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError, TypeError:
        return content
    if isinstance(parsed, dict | list):
        return json.dumps(parsed, indent=2, ensure_ascii=False)
    return content


@register.inclusion_tag("chat/ui/partials/_ai_usage.html")
def render_ai_usage(message, embedded=False):
    """What the run behind a bot message cost, from its completed AI task.

    Reads ``message.ai_tasks``, which the message views prefetch; the figures
    are the run's totals, so one row is the whole reply.
    """
    from workspace.ai.models import AITask

    task = next(
        (t for t in message.ai_tasks.all() if t.status == AITask.Status.COMPLETED),
        None,
    )
    if task is None:
        return {"usage": None}
    prompt, completion = task.prompt_tokens, task.completion_tokens
    total = (
        None
        if prompt is None and completion is None
        else (prompt or 0) + (completion or 0)
    )
    # The final call alone: a tool round reads a long prompt for a few tokens
    # of call, and would drag a whole-run figure well under the real speed.
    speed = None
    if task.answer_tokens is not None and task.answer_seconds:
        speed = round(task.answer_tokens / task.answer_seconds, 1)
    asked = task.input_data.get("reasoning_effort")
    return {
        "usage": {
            "model": task.model_used,
            "effort": dict(ReasoningEffort.choices).get(asked),
            "effort_refused": task.input_data.get("effort_refused", False),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "seconds": task.generation_seconds,
            "tokens_per_second": speed,
        },
        "embedded": embedded,
    }


@register.filter
def is_answer(message):
    """Whether the assistant wrote *message* to answer someone, and could write
    it again: a scheduled message or a check-in of its own answers nobody.

    Reads ``message.ai_tasks``, as ``render_ai_usage`` does: the task of an
    answer is the one that names the message it was asked for.
    """
    return any("message_id" in task.input_data for task in message.ai_tasks.all())


def _failure_reason(stored, result):
    """Why a stored tool call failed, or None when it did not.

    A failure is marked on the stored result. Rounds stored before that
    carry it in the result itself, as ``{"error": {"retryable", "reason"}}``:
    that exact shape only, since a tool hands back an API's own error body
    as the result of a call that worked.
    """
    if stored.get("outcome") == "failed":
        return result
    if not result.startswith('{"error"'):
        return None
    try:
        parsed = json.loads(result)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or parsed.keys() != {"error"}:
        return None
    error = parsed["error"]
    if (
        isinstance(error, dict)
        and error.keys() == {"retryable", "reason"}
        and isinstance(error["retryable"], bool)
        and isinstance(error["reason"], str)
    ):
        return error["reason"]
    return None


@register.inclusion_tag("chat/ui/partials/_ai_steps.html")
def render_ai_steps(message):
    """Flatten Message.tool_data rounds into a chronological step timeline.

    tool_data is overloaded: AI messages store a list of rounds, call system
    messages store a dict - only the list shape is rendered here. Step types:
    'thinking' (model reasoning), 'text' (intermediate assistant text emitted
    between tool rounds), 'tool' (one executed call).
    """
    from workspace.ai.tool_registry import ToolOutcome, tool_registry

    tool_data = getattr(message, "tool_data", None)
    if not isinstance(tool_data, list):
        return {
            "steps": [],
            "tool_count": 0,
            "has_reasoning": False,
            "collapsed": False,
        }

    steps = []
    for td_round in tool_data:
        if not isinstance(td_round, dict):
            continue
        thinking = td_round.get("thinking")
        if isinstance(thinking, str) and thinking.strip():
            steps.append({"type": "thinking", "text": thinking.strip()})
        assistant_content = td_round.get("assistant_content")
        if isinstance(assistant_content, str) and assistant_content.strip():
            steps.append({"type": "text", "text": assistant_content.strip()})
        results = td_round.get("results")
        if not isinstance(results, list):
            results = []
        results_by_id = {
            r.get("tool_call_id"): r for r in results if isinstance(r, dict)
        }
        tool_calls = td_round.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            function = tc.get("function") or {}
            name = function.get("name") or ""
            raw_args = function.get("arguments") or ""
            if not isinstance(raw_args, str):
                raw_args = json.dumps(raw_args, ensure_ascii=False)
            badge = tool_registry.get_badge(name)
            stored = results_by_id.get(tc.get("id"), {})
            result = stored.get("content")
            if not isinstance(result, str):
                result = ""
            reason = _failure_reason(stored, result)
            asked = stored.get("outcome") == ToolOutcome.ASKED
            steps.append(
                {
                    "type": "tool",
                    "icon": badge["icon"],
                    "label": badge["asked_label"] if asked else badge["label"],
                    "detail_key": badge["detail_key"] or "",
                    "arguments": raw_args,
                    "result": _pretty_result(result) if reason is None else reason,
                    "is_error": reason is not None,
                }
            )

    tool_count = sum(1 for s in steps if s["type"] == "tool")
    has_reasoning = any(s["type"] in ("thinking", "text") for s in steps)
    return {
        "steps": steps,
        "tool_count": tool_count,
        "has_reasoning": has_reasoning,
        "collapsed": has_reasoning or len(steps) > 3,
    }
