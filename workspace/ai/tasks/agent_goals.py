"""Autonomous agent goal Celery tasks (dispatcher + check-in worker)."""

import logging
from functools import partial

from celery import shared_task
from django.utils import timezone

from workspace.ai.metrics import AI_AGENT_CHECKINS
from workspace.ai.services.ai_task import close_task, keep_refused_effort, open_task
from workspace.ai.services.bot_access import run_refusal
from workspace.ai.services.bot_runs import produced_media, run_bot
from workspace.ai.services.chat_summary import maybe_dispatch_summary_update
from workspace.ai.services.conversation_history import (
    build_conversation_history,
    repeats_history,
    unprompted_run_note,
)
from workspace.ai.services.reasoning import effort_for
from workspace.ai.services.responses import post_bot_message
from workspace.common.celery_claim import cas_finalize, dispatch_due
from workspace.common.logging import scrub
from workspace.common.task_priority import LOW_PRIORITY

logger = logging.getLogger(__name__)


@shared_task(name="ai.dispatch_agent_goals", priority=LOW_PRIORITY)
def dispatch_agent_goals():
    """Find agent goals due for a check-in and dispatch a worker for each.

    Same claim-and-enqueue pattern as ``ai.dispatch_scheduled_messages``;
    only the due predicate differs (active goals whose ``next_check_at``
    has passed).
    """
    from workspace.ai.models import AgentGoal

    due = AgentGoal.objects.filter(
        status=AgentGoal.Status.ACTIVE,
        next_check_at__lte=timezone.now(),
    ).only("pk", "next_check_at")
    outcome = dispatch_due(
        due,
        run_agent_goal_check,
        claim_field="next_check_at",
        extra_where={"status": AgentGoal.Status.ACTIVE},
        label="agent goal check-in",
        log=logger,
    )
    if outcome.dispatched:
        logger.info("Dispatched %d agent goal check-in(s)", outcome.dispatched)
    return outcome.as_dict()


def _overdue_phrase(delta):
    """How long a deadline has been past, in the wording both prompts share.

    Anything under 24h truncates to "0 day(s)" through timedelta.days, which
    reads as not-overdue — the opposite of what this signal is for.
    """
    days = delta.days
    return f"{days} day(s)" if days else "less than a day"


def _build_goal_instruction(goal, user_tz):
    """Build the system-prompt injection describing this check-in."""
    now = timezone.now()
    deadline_line = ""
    is_overdue = bool(goal.deadline) and goal.deadline < now
    overdue_for = _overdue_phrase(now - goal.deadline) if is_overdue else ""
    if goal.deadline:
        deadline_local = goal.deadline.astimezone(user_tz)
        overdue_note = f" — OVERDUE by {overdue_for}" if is_overdue else ""
        deadline_line = (
            f"- Deadline: {deadline_local.strftime('%Y-%m-%d %H:%M')}{overdue_note}\n"
        )

    # The mission brief comes from the user, so it outranks anything the agent
    # wrote in its own notes when the two disagree.
    brief_lines = ""
    if goal.success_criteria:
        brief_lines += f"- Definition of done: {goal.success_criteria}\n"
    if goal.constraints:
        brief_lines += f"- Constraints set by the user: {goal.constraints}\n"
    if goal.reporting:
        brief_lines += f"- When the user wants to hear from you: {goal.reporting}\n"

    constraints_clause = (
        " and respecting the constraints above" if goal.constraints else ""
    )
    done_clause = (
        " (measured against the definition of done above)"
        if goal.success_criteria
        else ""
    )
    report_source = "reporting rule above" if goal.reporting else "goal"

    # The deadline is inert everywhere else: no dispatcher predicate reads it,
    # and the worker reparks next_check_at on every run, so an unclosed goal
    # keeps waking up indefinitely. Past the deadline, closing is the default.
    overdue_clause = ""
    if is_overdue:
        overdue_clause = (
            f"\n\nThe deadline passed {overdue_for} ago. Unless the user has "
            f"since asked you to keep going, close this goal NOW with "
            f"complete_agent_goal — state in the outcome what was achieved and that "
            f"the deadline expired. Do not keep checking in on an expired goal."
        )

    notes_block = goal.notes or "(none yet — this is your first check-in)"
    elapsed_days = (now - goal.created_at).days

    return (
        f"\n\n## Autonomous goal check-in\n"
        f"You are waking up autonomously — the user has NOT sent a message — to work "
        f"on this long-term goal:\n"
        f"- Goal id: {goal.uuid}\n"
        f'- Title: "{goal.title}"\n'
        f"- Objective: {goal.goal}\n"
        f"- Started {elapsed_days} day(s) ago; this is check-in #{goal.check_count + 1}.\n"
        f"{deadline_line}"
        f"{brief_lines}"
        f"- Your private notes from previous check-ins:\n{notes_block}\n\n"
        f"This check-in is SILENT BY DEFAULT. The user sees nothing of what "
        f"happens here: any plain text you write is discarded, never delivered. "
        f"The ONLY way to reach the user is the send_user_message tool.\n\n"
        f"Do the following now:\n"
        f"1. Work on the goal, using your tools when helpful{constraints_clause}.\n"
        f"2. Save your updated private notes with update_agent_goal (goal_id above) — "
        f"they are your only memory until the next check-in.\n"
        f"3. Choose when to check in next and set it with update_agent_goal's "
        f"next_check_at. If you don't, the next check-in defaults to 24 hours from now.\n"
        f"4. If the goal is achieved{done_clause} or no longer relevant, call "
        f"complete_agent_goal.\n"
        f"5. Only if you found something genuinely worth telling the user — a "
        f"result, an important change, a deadline at risk, or what the "
        f"{report_source} says to report — call send_user_message with that "
        f"message, written naturally "
        f"(do not mention check-ins or that you are an automated process). Do NOT "
        f"message just to say you checked and found nothing: staying silent is "
        f"the normal outcome of most check-ins."
        f"{overdue_clause}"
    )


@shared_task(
    name="ai.run_agent_goal_check", priority=LOW_PRIORITY, bind=True, max_retries=0
)
def run_agent_goal_check(self, goal_id: str, claim_token: str):
    """Run one autonomous check-in: load goal, advance, let the agent work.

    The claim is finalised via :func:`cas_finalize` keyed on the
    dispatcher's ``claim_token`` (same duplicate-delivery protection as
    ``ai.generate_scheduled_response``). The finalize parks
    ``next_check_at`` at ``now + FALLBACK_CHECK_INTERVAL`` *before* the
    LLM run: the agent overrides it by calling update_agent_goal during
    the run, and a crashed or forgetful run resumes in a day instead of
    re-firing immediately or going quiet forever.

    Check-ins are silent by default: the model's final text is discarded
    and only messages explicitly queued through the send_user_message
    tool are posted to the conversation.
    """
    from django.contrib.auth import get_user_model

    from workspace.ai.models import AgentGoal, AITask, BotProfile
    from workspace.ai.prompts.chat import build_chat_messages
    from workspace.chat.models import Conversation
    from workspace.users.services.settings import get_user_timezone

    User = get_user_model()

    try:
        goal = AgentGoal.objects.get(pk=goal_id)
    except AgentGoal.DoesNotExist:
        logger.error("Agent goal not found: %s", scrub(goal_id))
        return {"status": "error", "error": "Goal not found"}

    if goal.status != AgentGoal.Status.ACTIVE:
        return {"status": "skipped", "reason": "not_active"}

    now = timezone.now()
    if not cas_finalize(
        AgentGoal,
        goal_id,
        claim_field="next_check_at",
        claim_token=claim_token,
        updates={
            "last_checked_at": now,
            "next_check_at": now + AgentGoal.FALLBACK_CHECK_INTERVAL,
            "check_count": goal.check_count + 1,
        },
        extra_where={"status": AgentGoal.Status.ACTIVE},
    ):
        logger.info(
            "Agent goal check-in skipped (claimed by another worker): goal=%s",
            scrub(goal_id),
        )
        return {"status": "skipped", "reason": "already_claimed"}

    try:
        bot_user = User.objects.get(pk=goal.bot_id)
        bot_profile = BotProfile.objects.get(user=bot_user)
        conversation = Conversation.objects.get(pk=goal.conversation_id)
    except User.DoesNotExist, BotProfile.DoesNotExist, Conversation.DoesNotExist:
        logger.error(
            "Agent goal check-in failed: goal=%s - bot or conversation not found",
            scrub(goal_id),
        )
        return {"status": "error", "error": "Not found"}

    human_user = User.objects.filter(pk=goal.created_by_id).first()

    # Same rule as scheduled messages: the check-in works with the creator's
    # data, so losing the conversation, the account or the bot ends the goal.
    refusal = run_refusal(bot_profile, human_user, conversation.pk)
    if refusal:
        now = timezone.now()
        AgentGoal.objects.filter(pk=goal.pk, status=AgentGoal.Status.ACTIVE).update(
            status=AgentGoal.Status.ABANDONED,
            outcome="Stopped: the user who set this goal can no longer use this bot here.",
            closed_at=now,
            updated_at=now,
        )
        logger.info("Agent goal abandoned (%s): goal=%s", refusal, scrub(goal_id))
        return {"status": "skipped", "reason": refusal}

    user_tz = get_user_timezone(human_user or goal.created_by)

    # Taken before the history is read: what the run had read is told by it.
    started_at = timezone.now()
    history = build_conversation_history(str(conversation.pk), bot_profile, human_user)

    bot_name = bot_user.get_full_name() or bot_user.username

    messages = build_chat_messages(
        bot_profile.system_prompt + _build_goal_instruction(goal, user_tz),
        history.messages,
        bot_name=bot_name,
        user=human_user,
        bot=bot_user,
        summary=history.summary,
        situation=unprompted_run_note(history.window, bot_user.id),
    )

    effort = effort_for(human_user)
    ai_task = open_task(
        bot_user,
        AITask.TaskType.AGENT,
        {
            "goal_id": goal_id,
            "conversation_id": str(conversation.pk),
            **({"reasoning_effort": effort} if effort else {}),
        },
        running=True,
        started_at=started_at,
    )

    try:
        # agent_checkin marks the run for send_user_message, which refuses to
        # queue outside a check-in (in normal chat the reply IS the message).
        # It is what checks the message: the final text is no message here.
        run = run_bot(
            bot_profile,
            human_user,
            bot_user,
            str(conversation.pk),
            messages,
            context={
                "agent_checkin": True,
                "is_repeat": partial(repeats_history, history.window, bot_user.id),
            },
            expects_answer=False,
            reasoning_effort=effort,
        )
        keep_refused_effort(ai_task, run)

        # Check-ins are silent by default: the model's final plain text is
        # never shown to the user. What gets delivered is what the agent
        # deliberately addressed to them - a message queued through
        # send_user_message, or media a tool produced to be sent.
        queued = [m for m in run.context.get("agent_messages", []) if m.strip()]
        if not queued and not produced_media(run.context):
            close_task(
                ai_task,
                AITask.Status.COMPLETED,
                result="[SILENT]",
                raw_messages=run.raw_messages,
                **run.task_fields(),
            )
            AI_AGENT_CHECKINS.labels(outcome="silent").inc()
            logger.info("Agent check-in done silently: goal=%s", scrub(goal_id))
            return {"status": "ok", "reason": "silent"}

        # The user may have paused or stopped the goal while the LLM run was
        # in flight - in that case they asked not to be contacted, so drop
        # the queued messages. When the *agent* closed the goal itself during
        # this run (its tools set the flag below), the final wrap-up message
        # is legitimate and still goes out.
        current_status = (
            AgentGoal.objects.filter(pk=goal_id)
            .values_list("status", flat=True)
            .first()
        )
        if current_status != AgentGoal.Status.ACTIVE and not run.context.get(
            "agent_goal_changed"
        ):
            close_task(
                ai_task,
                AITask.Status.COMPLETED,
                result="[SUPPRESSED]",
                raw_messages=run.raw_messages,
                **run.task_fields(),
            )
            AI_AGENT_CHECKINS.labels(outcome="suppressed").inc()
            logger.info(
                "Agent check-in message suppressed (goal closed by user mid-run): "
                "goal=%s status=%s",
                scrub(goal_id),
                current_status,
            )
            return {"status": "skipped", "reason": "goal_closed_by_user"}

        posted = post_bot_message(
            conversation, bot_user, run, ai_task, body="\n\n".join(queued)
        )
        if posted is None:
            AI_AGENT_CHECKINS.labels(outcome="suppressed").inc()
            logger.info(
                "Agent check-in message dropped, task already closed: goal=%s",
                scrub(goal_id),
            )
            return {"status": "skipped", "reason": "task_closed"}
        body, bot_message = posted

        maybe_dispatch_summary_update(str(conversation.pk), history.summary)

        AI_AGENT_CHECKINS.labels(outcome="message").inc()
        logger.info(
            "Agent check-in posted a message: goal=%s conversation=%s tokens=%s+%s",
            scrub(goal_id),
            scrub(conversation.pk),
            run.usage.input_tokens,
            run.usage.output_tokens,
        )
        return {"status": "ok", "message_id": str(bot_message.uuid)}

    except Exception as e:
        AI_AGENT_CHECKINS.labels(outcome="error").inc()
        # Unlike chat and scheduled generation, a failed check-in must not
        # post an error message: the user never asked for this run, and the
        # silent-default contract holds on failure too. The fallback
        # next_check_at written at claim time already schedules the retry.
        close_task(ai_task, AITask.Status.FAILED, error=str(e))
        logger.exception("Agent goal check-in failed: goal=%s", scrub(goal_id))
        return {"status": "error", "error": str(e)}
