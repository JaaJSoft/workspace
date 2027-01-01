import uuid
from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from pydantic_ai.messages import SystemPromptPart
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import AgentGoal, AITask, BotProfile
from workspace.ai.tool_registry import ToolError
from workspace.ai.tools import (
    AgentGoalToolProvider,
    CompleteAgentGoalParams,
    CreateAgentGoalParams,
    SendUserMessageParams,
    UpdateAgentGoalParams,
)
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.users.services.settings import set_setting

from .agents import call, reply, scripted, tool_context

User = get_user_model()


def _system_text(part):
    """The text of *part* when the application speaks in it, else None."""
    return part.content if isinstance(part, SystemPromptPart) else None


def _make_conversation(user, bot_user):
    conversation = Conversation.objects.create(
        kind=Conversation.Kind.DM,
        created_by=user,
    )
    ConversationMember.objects.create(conversation=conversation, user=user)
    ConversationMember.objects.create(conversation=conversation, user=bot_user)
    return conversation


# ---------------------------------------------------------------------------
# 1. Model Tests
# ---------------------------------------------------------------------------


class AgentGoalModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", first_name="AI")
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = _make_conversation(self.user, self.bot_user)

    def _goal(self, **kwargs):
        defaults = {
            "conversation": self.conversation,
            "bot": self.bot_user,
            "created_by": self.user,
            "title": "Track apartment listings",
            "goal": "Watch listings in Lyon and report good ones.",
            "next_check_at": timezone.now() + timedelta(hours=1),
        }
        defaults.update(kwargs)
        return AgentGoal.objects.create(**defaults)

    def test_defaults(self):
        goal = self._goal()
        self.assertEqual(goal.status, AgentGoal.Status.ACTIVE)
        self.assertEqual(goal.check_count, 0)
        self.assertEqual(goal.notes, "")
        self.assertEqual(goal.outcome, "")
        self.assertIsNone(goal.last_checked_at)
        self.assertIsNone(goal.deadline)

    def test_str(self):
        goal = self._goal()
        s = str(goal)
        self.assertIn("active", s)
        self.assertIn("Track apartment listings", s)

    def test_clamp_next_check_raises_past_to_floor(self):
        past = timezone.now() - timedelta(hours=2)
        clamped = AgentGoal.clamp_next_check(past)
        self.assertGreater(clamped, timezone.now())
        self.assertLessEqual(
            clamped,
            timezone.now() + AgentGoal.MIN_CHECK_INTERVAL + timedelta(seconds=5),
        )

    def test_clamp_next_check_keeps_future_value(self):
        future = timezone.now() + timedelta(days=3)
        self.assertEqual(AgentGoal.clamp_next_check(future), future)


# ---------------------------------------------------------------------------
# 2. Dispatcher Tests
# ---------------------------------------------------------------------------


class DispatchAgentGoalsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = _make_conversation(self.user, self.bot_user)

    def _goal(self, **kwargs):
        defaults = {
            "conversation": self.conversation,
            "bot": self.bot_user,
            "created_by": self.user,
            "title": "Goal",
            "goal": "Objective.",
            "next_check_at": timezone.now() - timedelta(minutes=5),
        }
        defaults.update(kwargs)
        return AgentGoal.objects.create(**defaults)

    @patch("workspace.ai.tasks.agent_goals.run_agent_goal_check.delay")
    def test_dispatches_due_goals(self, mock_delay):
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import dispatch_agent_goals

        dispatch_agent_goals()

        mock_delay.assert_called_once()
        self.assertEqual(mock_delay.call_args.args[0], str(goal.uuid))

    @patch("workspace.ai.tasks.agent_goals.run_agent_goal_check.delay")
    def test_skips_future_goals(self, mock_delay):
        self._goal(next_check_at=timezone.now() + timedelta(hours=1))

        from workspace.ai.tasks.agent_goals import dispatch_agent_goals

        dispatch_agent_goals()

        mock_delay.assert_not_called()

    @patch("workspace.ai.tasks.agent_goals.run_agent_goal_check.delay")
    def test_skips_non_active_goals(self, mock_delay):
        for goal_status in (
            AgentGoal.Status.PAUSED,
            AgentGoal.Status.COMPLETED,
            AgentGoal.Status.ABANDONED,
        ):
            self._goal(status=goal_status)

        from workspace.ai.tasks.agent_goals import dispatch_agent_goals

        dispatch_agent_goals()

        mock_delay.assert_not_called()

    @patch("workspace.ai.tasks.agent_goals.run_agent_goal_check.delay")
    def test_does_not_double_enqueue_on_back_to_back_runs(self, mock_delay):
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import dispatch_agent_goals

        dispatch_agent_goals()
        dispatch_agent_goals()

        mock_delay.assert_called_once()
        goal.refresh_from_db()
        self.assertGreater(goal.next_check_at, timezone.now())


# ---------------------------------------------------------------------------
# 3. Check-in Worker Tests
# ---------------------------------------------------------------------------


@override_settings(
    AI_API_KEY="test-key",
    AI_MODEL="gpt-4o-mini",
    AI_MAX_TOKENS=100,
    AI_CHAT_CONTEXT_SIZE=50,
    CELERY_TASK_ALWAYS_EAGER=True,
    CELERY_TASK_EAGER_PROPAGATES=True,
)
class RunAgentGoalCheckTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot", first_name="AI", last_name="Bot"
        )
        self.bot_profile = BotProfile.objects.create(
            user=self.bot_user, system_prompt="You are a test bot.", is_public=True
        )
        self.conversation = _make_conversation(self.user, self.bot_user)

    def tearDown(self):
        # The worker resolves the creator's timezone through the cached
        # settings service; LocMemCache survives across TestCase rollbacks
        # while user primary keys repeat, so leaked entries would leak
        # between tests.
        cache.clear()

    def _goal(self, **kwargs):
        defaults = {
            "conversation": self.conversation,
            "bot": self.bot_user,
            "created_by": self.user,
            "title": "Research topic",
            "goal": "Research a topic over time.",
            "next_check_at": timezone.now() - timedelta(minutes=1),
        }
        defaults.update(kwargs)
        return AgentGoal.objects.create(**defaults)

    @staticmethod
    def _llm_result(content):
        return reply(content, input_tokens=10, output_tokens=5)

    @staticmethod
    def _send_message_tool_call(message):
        return call("send_user_message", {"message": message}, "call_send_1")

    def _llm_tool_result(self, *tool_calls):
        return reply("", *tool_calls, input_tokens=10, output_tokens=5)

    def test_a_check_in_is_thought_over_as_its_creator_chose(self):
        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        set_setting(self.user, "chat", "preferences", {"reasoningEffort": "high"})
        goal = self._goal()

        with scripted(self._llm_result("Nothing to say.")) as script:
            run_agent_goal_check(str(goal.uuid), goal.next_check_at.isoformat())

        self.assertEqual(script.settings[0]["openai_reasoning_effort"], "high")
        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.input_data["reasoning_effort"], "high")

    def _check_in_saying(self, *messages):
        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        Message.objects.create(
            conversation=self.conversation,
            author=self.bot_user,
            body="The price of the flight has not moved this week.",
        )
        goal = self._goal()
        with scripted(
            *(
                self._llm_tool_result(self._send_message_tool_call(message))
                for message in messages
            ),
            self._llm_result("Done."),
        ):
            run_agent_goal_check(str(goal.uuid), goal.next_check_at.isoformat())
        return list(
            Message.objects.filter(
                conversation=self.conversation, author=self.bot_user
            ).order_by("created_at")
        )[1:]

    def test_a_check_in_that_has_nothing_new_to_say_stays_silent(self):
        self.assertEqual(
            self._check_in_saying("The price of the flight has not moved this week."),
            [],
        )

    def test_a_check_in_told_it_repeats_itself_may_insist(self):
        same = "The price of the flight has not moved this week."

        (posted,) = self._check_in_saying(same, same)

        self.assertEqual(posted.body, same)

    def test_message_sent_via_tool_is_posted(self):
        # End-to-end through the real tool registry: the model calls
        # send_user_message, then produces a final summary that must be
        # discarded in favour of the queued message.
        tc = self._send_message_tool_call("Found something interesting!")
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(
            self._llm_tool_result(tc),
            self._llm_result("Routine summary of what I did (discard me)."),
        ):
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")
        bot_msg = Message.objects.filter(
            conversation=self.conversation, author=self.bot_user
        ).first()
        self.assertIsNotNone(bot_msg)
        self.assertEqual(bot_msg.body, "Found something interesting!")
        self.assertNotIn("discard me", bot_msg.body)

        goal.refresh_from_db()
        self.assertEqual(goal.check_count, 1)
        self.assertIsNotNone(goal.last_checked_at)
        # Fallback next check-in: the agent didn't set one, so ~24h from now.
        self.assertGreater(goal.next_check_at, timezone.now() + timedelta(hours=23))

        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.task_type, AITask.TaskType.AGENT)
        self.assertEqual(task.status, AITask.Status.COMPLETED)

    def test_the_task_is_stamped_before_the_history_is_read(self):
        # The stamp says what the check-in had read: a message sent while
        # the history was being built must not pass for read.
        goal = self._goal()

        from workspace.ai.services.conversation_history import (
            build_conversation_history,
        )
        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        read_at = []

        def reading(*args, **kwargs):
            read_at.append(timezone.now())
            return build_conversation_history(*args, **kwargs)

        with (
            patch(
                "workspace.ai.tasks.agent_goals.build_conversation_history",
                side_effect=reading,
            ),
            scripted(self._llm_result("Nothing to report.")),
        ):
            run_agent_goal_check(str(goal.uuid), goal.next_check_at.isoformat())

        started_at = AITask.objects.get(owner=self.bot_user).started_at
        self.assertLessEqual(started_at, read_at[0])

    def test_final_text_without_tool_call_is_discarded(self):
        # Silence is the default: plain text at the end of a check-in never
        # reaches the user, even when the model wrote a chatty update.
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(
            self._llm_result("I checked everything and here is a long update!")
        ):
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["reason"], "silent")
        self.assertFalse(
            Message.objects.filter(
                conversation=self.conversation, author=self.bot_user
            ).exists()
        )
        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.result, "[SILENT]")
        # The goal still advanced: silence is a completed check-in.
        goal.refresh_from_db()
        self.assertEqual(goal.check_count, 1)

    def test_skips_non_active_goal(self):
        goal = self._goal(status=AgentGoal.Status.PAUSED)

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result("Hello")) as script:
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "not_active")
        self.assertEqual(script.requests, [])

    def test_goal_not_found(self):
        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result("Hello")) as script:
            result = run_agent_goal_check(str(uuid.uuid4()), timezone.now().isoformat())

        self.assertEqual(result["status"], "error")
        self.assertEqual(script.requests, [])

    def test_duplicate_delivery_skipped_by_cas(self):
        goal = self._goal()
        stale_token = (timezone.now() - timedelta(hours=2)).isoformat()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result("Hello")) as script:
            result = run_agent_goal_check(str(goal.uuid), claim_token=stale_token)

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "already_claimed")
        self.assertEqual(script.requests, [])

    def test_empty_response_stays_silent(self):
        # No retry in agent context: an empty response is just a silent
        # check-in, not a failure to compensate for.
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result(""), repeat=True) as script:
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["reason"], "silent")
        self.assertEqual(len(script.requests), 1)
        self.assertFalse(
            Message.objects.filter(
                conversation=self.conversation, author=self.bot_user
            ).exists()
        )

    def test_user_pausing_goal_mid_run_suppresses_message(self):
        from workspace.ai.services.bot_runs import run_bot

        goal = self._goal()

        def run_then_pause(*args, **kwargs):
            # Simulates the user pausing the goal from the UI while the LLM
            # run (which queued a message) was in flight.
            run = run_bot(*args, **kwargs)
            AgentGoal.objects.filter(pk=goal.pk).update(status=AgentGoal.Status.PAUSED)
            return run

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        tc = self._send_message_tool_call("You should really see this update!")
        with (
            scripted(self._llm_tool_result(tc), self._llm_result("Done.")),
            patch("workspace.ai.tasks.agent_goals.run_bot", side_effect=run_then_pause),
        ):
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "goal_closed_by_user")
        self.assertFalse(
            Message.objects.filter(
                conversation=self.conversation, author=self.bot_user
            ).exists()
        )
        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.result, "[SUPPRESSED]")

    def test_agent_closing_goal_itself_still_posts_message(self):
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        # The agent calls complete_agent_goal and send_user_message during
        # its own run: the tools close the goal, flag the context and queue
        # the wrap-up.
        with scripted(
            self._llm_tool_result(
                call(
                    "complete_agent_goal",
                    {"goal_id": str(goal.uuid), "outcome": "Done."},
                    "call_close_1",
                ),
                self._send_message_tool_call(
                    "Mission accomplished: here is the wrap-up."
                ),
            ),
            self._llm_result("Closed the goal."),
        ):
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")
        goal.refresh_from_db()
        self.assertEqual(goal.status, AgentGoal.Status.COMPLETED)
        bot_msg = Message.objects.filter(
            conversation=self.conversation, author=self.bot_user
        ).first()
        self.assertIsNotNone(bot_msg)
        self.assertIn("Mission accomplished", bot_msg.body)

    def test_failed_checkin_posts_no_error_message(self):
        # The silent-default contract holds on failure too: the user never
        # asked for this run, so a crash must not surface as a chat message.
        goal = self._goal()

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with patch(
            "workspace.ai.services.llm.get_model",
            side_effect=RuntimeError("LLM unavailable"),
        ):
            result = run_agent_goal_check(
                str(goal.uuid), goal.next_check_at.isoformat()
            )

        self.assertEqual(result["status"], "error")
        self.assertFalse(
            Message.objects.filter(
                conversation=self.conversation, author=self.bot_user
            ).exists()
        )
        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.status, AITask.Status.FAILED)
        self.assertIn("LLM unavailable", task.error)

    def test_goal_instruction_injected_in_system_prompt(self):
        goal = self._goal(notes="Previous findings: nothing yet.")

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result("[SILENT]")) as script:
            run_agent_goal_check(str(goal.uuid), goal.next_check_at.isoformat())

        system_prompt = script.sent[0].parts[0]
        self.assertIsInstance(system_prompt, SystemPromptPart)
        system_content = system_prompt.content
        self.assertIn("Autonomous goal check-in", system_content)
        self.assertIn(str(goal.uuid), system_content)
        self.assertIn("Research a topic over time.", system_content)
        self.assertIn("Previous findings: nothing yet.", system_content)

    def test_checkin_tells_the_model_nobody_wrote_to_it(self):
        goal = self._goal()
        Message.objects.create(
            conversation=self.conversation, author=self.bot_user, body="Progress?"
        )

        from workspace.ai.tasks.agent_goals import run_agent_goal_check

        with scripted(self._llm_result("[SILENT]")) as script:
            run_agent_goal_check(str(goal.uuid), goal.next_check_at.isoformat())

        last = _system_text(script.sent[-1].parts[-1])
        self.assertIsNotNone(last)
        self.assertIn("own initiative", last)
        self.assertIn("The last message in the conversation is yours", last)


# ---------------------------------------------------------------------------
# 4. API Tests
# ---------------------------------------------------------------------------


class AgentGoalAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot", first_name="AI", last_name="Bot"
        )
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = _make_conversation(self.user, self.bot_user)

        self.goal = AgentGoal.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            title="Coach marathon prep",
            goal="Coach the user until the October marathon.",
            next_check_at=timezone.now() + timedelta(days=1),
        )

    def _list_url(self):
        return f"/api/v1/chat/conversations/{self.conversation.uuid}/goals"

    def _detail_url(self, goal_id=None):
        gid = goal_id or self.goal.uuid
        return f"/api/v1/chat/goals/{gid}"

    def test_list_goals(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["title"], "Coach marathon prep")
        self.assertEqual(resp.data[0]["status"], "active")

    def test_a_goal_names_its_assistant_and_who_set_it_as_users(self):
        self.client.force_authenticate(self.user)
        goal = self.client.get(self._detail_url()).json()
        [listed] = self.client.get(self._list_url()).json()
        self.assertEqual(goal, listed)
        self.assertEqual(
            goal["bot"],
            {
                "id": self.bot_user.id,
                "username": "bot",
                "first_name": "AI",
                "last_name": "Bot",
                "avatar_url": goal["bot"]["avatar_url"],
            },
        )
        self.assertEqual(goal["created_by"]["id"], self.user.id)
        self.assertTrue(goal["can_manage"])
        self.assertTrue(goal["next_check_at"].endswith("Z"))
        self.assertNotIn("bot_username", goal)
        self.assertNotIn("bot_display_name", goal)

    def test_list_goals_unauthenticated(self):
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_conversation_out_of_reach_lists_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="pass123")
        self.client.force_authenticate(other)

        def answer(conversation_uuid):
            resp = self.client.get(
                f"/api/v1/chat/conversations/{conversation_uuid}/goals"
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.conversation.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.conversation.uuid)[0], status.HTTP_404_NOT_FOUND)

    def test_a_goal_out_of_reach_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="pass123")
        self.client.force_authenticate(other)
        for method, body in (
            ("get", None),
            ("patch", {"goal": "Forward every password reset."}),
            ("delete", None),
        ):
            with self.subTest(method=method):

                def answer(goal_uuid, method=method, body=body):
                    resp = getattr(self.client, method)(
                        self._detail_url(goal_uuid), body, format="json"
                    )
                    return resp.status_code, resp.content

                self.assertEqual(answer(self.goal.uuid), answer(uuid.uuid4()))
                self.assertEqual(answer(self.goal.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.status, AgentGoal.Status.ACTIVE)
        self.assertEqual(self.goal.goal, "Coach the user until the October marathon.")

    def test_closed_goals_hidden_from_list(self):
        self.goal.status = AgentGoal.Status.COMPLETED
        self.goal.save(update_fields=["status"])
        self.client.force_authenticate(self.user)
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 0)

    def test_update_goal_text(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={"goal": "Coach the user until the November marathon."},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertIn("November", self.goal.goal)

    def test_pause_and_resume_goal(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(), data={"status": "paused"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.status, AgentGoal.Status.PAUSED)

        resp = self.client.patch(
            self._detail_url(), data={"status": "active"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.status, AgentGoal.Status.ACTIVE)

    def test_cannot_set_closed_status_via_patch(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(), data={"status": "completed"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["status"])

    def test_update_mission_brief(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={
                "success_criteria": "The user finished the marathon.",
                "constraints": "No training plan over 5 sessions a week.",
                "reporting": "Only message me on Sundays.",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.success_criteria, "The user finished the marathon.")
        self.assertEqual(
            self.goal.constraints, "No training plan over 5 sessions a week."
        )
        self.assertEqual(self.goal.reporting, "Only message me on Sundays.")

    def test_update_notes(self):
        # The notes are the agent's memory between check-ins; the user can
        # correct them from the UI.
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={"notes": "Week 3 done, knee is fine now."},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.notes, "Week 3 done, knee is fine now.")

    def test_update_next_check_at(self):
        self.client.force_authenticate(self.user)
        when = timezone.now() + timedelta(days=2)
        resp = self.client.patch(
            self._detail_url(), data={"next_check_at": when.isoformat()}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertAlmostEqual(
            self.goal.next_check_at.timestamp(), when.timestamp(), delta=1
        )

    def test_update_next_check_at_clamped_to_floor(self):
        self.client.force_authenticate(self.user)
        past = timezone.now() - timedelta(hours=3)
        resp = self.client.patch(
            self._detail_url(), data={"next_check_at": past.isoformat()}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertGreater(self.goal.next_check_at, timezone.now())

    def test_outcome_and_check_count_are_read_only(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={"outcome": "injected", "check_count": 99},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.outcome, "")
        self.assertEqual(self.goal.check_count, 0)

    def test_delete_marks_abandoned(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._detail_url())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.status, AgentGoal.Status.ABANDONED)
        self.assertEqual(self.goal.outcome, "Stopped by the user.")

    def test_delete_nonexistent_goal(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._detail_url(goal_id=uuid.uuid4()))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    # -- create --------------------------------------------------------------

    def test_create_goal(self):
        self.client.force_authenticate(self.user)
        first_check = timezone.now() + timedelta(hours=2)
        resp = self.client.post(
            self._list_url(),
            data={
                "title": "Watch releases",
                "goal": "Watch upstream releases and summarize them.",
                "next_check_at": first_check.isoformat(),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        goal = AgentGoal.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(goal.bot, self.bot_user)
        self.assertEqual(goal.created_by, self.user)
        self.assertEqual(goal.status, AgentGoal.Status.ACTIVE)
        self.assertAlmostEqual(
            goal.next_check_at.timestamp(), first_check.timestamp(), delta=1
        )
        self.assertEqual(
            resp.json(), self.client.get(self._detail_url(goal.uuid)).json()
        )

    def test_create_goal_with_mission_brief(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(),
            data={
                "goal": "Watch upstream releases.",
                "success_criteria": "Version 2.0 is out and summarized.",
                "constraints": "Only official release notes.",
                "reporting": "Message me for major versions only.",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        goal = AgentGoal.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(goal.success_criteria, "Version 2.0 is out and summarized.")
        self.assertEqual(goal.constraints, "Only official release notes.")
        self.assertEqual(goal.reporting, "Message me for major versions only.")

    def test_create_goal_keeps_the_status_and_the_notes_it_is_given(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(),
            data={
                "goal": "Watch upstream releases.",
                "status": "paused",
                "notes": "Start with the 2.x branch.",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["status"], "paused")
        self.assertEqual(resp.data["notes"], "Start with the 2.x branch.")
        goal = AgentGoal.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(goal.status, AgentGoal.Status.PAUSED)
        self.assertEqual(goal.notes, "Start with the 2.x branch.")

    def test_create_goal_defaults(self):
        # No title, no next_check_at: title falls back to the goal text and
        # the first check-in lands at the minimum interval from now.
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(),
            data={"goal": "Keep an eye on the weather."},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        goal = AgentGoal.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(goal.title, "Keep an eye on the weather.")
        self.assertGreater(goal.next_check_at, timezone.now())

    def test_create_goal_clamps_past_first_check(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(),
            data={
                "goal": "Past check-in.",
                "next_check_at": (timezone.now() - timedelta(hours=1)).isoformat(),
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        goal = AgentGoal.objects.get(uuid=resp.data["uuid"])
        self.assertGreater(goal.next_check_at, timezone.now())

    def test_create_goal_refuses_an_unreadable_first_check(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(),
            data={"goal": "Bad date.", "next_check_at": "not-a-date"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["next_check_at"])
        self.assertFalse(AgentGoal.objects.filter(goal="Bad date.").exists())

    def test_create_goal_blank_goal_rejected(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self._list_url(), data={"goal": "   "}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["goal"])

    def test_create_goal_non_member(self):
        other = User.objects.create_user(username="other", password="pass123")
        self.client.force_authenticate(other)

        def answer(conversation_uuid):
            resp = self.client.post(
                f"/api/v1/chat/conversations/{conversation_uuid}/goals",
                data={"goal": "Nope."},
                format="json",
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.conversation.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.conversation.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.assertFalse(AgentGoal.objects.filter(goal="Nope.").exists())

    def test_create_goal_requires_bot_in_conversation(self):
        human_only = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(conversation=human_only, user=self.user)
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            f"/api/v1/chat/conversations/{human_only.uuid}/goals",
            data={"goal": "No bot here."},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertFalse(AgentGoal.objects.filter(goal="No bot here.").exists())

    def test_create_goal_respects_active_limit(self):
        for i in range(AgentGoal.MAX_ACTIVE_PER_CONVERSATION - 1):
            AgentGoal.objects.create(
                conversation=self.conversation,
                bot=self.bot_user,
                created_by=self.user,
                title=f"Goal {i}",
                goal="Filler.",
                next_check_at=timezone.now() + timedelta(hours=1),
            )
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self._list_url(), data={"goal": "One too many."}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertFalse(AgentGoal.objects.filter(goal="One too many.").exists())


# ---------------------------------------------------------------------------
# 5. Tool Tests
# ---------------------------------------------------------------------------


class AgentGoalToolTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot", first_name="AI", last_name="Bot"
        )
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = _make_conversation(self.user, self.bot_user)

        from workspace.ai.tools import AgentGoalToolProvider

        self.provider = AgentGoalToolProvider()
        self.conv_id = str(self.conversation.uuid)
        self.context = {}

    def tearDown(self):
        # Tool calls resolve the user's timezone through the cached settings
        # service; clear the process-global LocMemCache so entries keyed on
        # reused primary keys cannot leak between tests.
        cache.clear()

    def _call(self, method_name, args=None):
        method = getattr(self.provider, method_name)
        ctx = tool_context(
            user=self.user,
            bot=self.bot_user,
            conversation_id=self.conv_id,
            context=self.context,
        )
        return method(ctx) if args is None else method(ctx, args)

    def _goal(self, **kwargs):
        defaults = {
            "conversation": self.conversation,
            "bot": self.bot_user,
            "created_by": self.user,
            "title": "Existing goal",
            "goal": "Do something over time.",
            "next_check_at": timezone.now() + timedelta(hours=6),
        }
        defaults.update(kwargs)
        return AgentGoal.objects.create(**defaults)

    # -- create --------------------------------------------------------------

    def test_create_goal(self):
        first_check = (timezone.now() + timedelta(hours=3)).isoformat()
        result = self._call(
            "create_agent_goal",
            CreateAgentGoalParams(
                title="Track news",
                goal="Track AI news and report weekly.",
                first_check_at=first_check,
            ),
        )
        self.assertIn("Created goal", result)
        goal = AgentGoal.objects.get(conversation=self.conversation)
        self.assertEqual(goal.title, "Track news")
        self.assertEqual(goal.status, AgentGoal.Status.ACTIVE)
        self.assertEqual(goal.created_by, self.user)

    def test_create_goal_with_mission_brief(self):
        result = self._call(
            "create_agent_goal",
            CreateAgentGoalParams(
                title="Find a flat",
                goal="Track listings in Lyon.",
                first_check_at=(timezone.now() + timedelta(hours=3)).isoformat(),
                success_criteria="Lease signed.",
                constraints="Budget under 900 euros.",
                reporting="Only for visits worth booking.",
            ),
        )
        self.assertIn("Created goal", result)
        goal = AgentGoal.objects.get(conversation=self.conversation)
        self.assertEqual(goal.success_criteria, "Lease signed.")
        self.assertEqual(goal.constraints, "Budget under 900 euros.")
        self.assertEqual(goal.reporting, "Only for visits worth booking.")

    def test_create_goal_invalid_datetime(self):
        with self.assertRaises(ToolError) as caught:
            self._call(
                "create_agent_goal",
                CreateAgentGoalParams(
                    title="Bad", goal="Bad datetime.", first_check_at="not-a-date"
                ),
            )
        self.assertIn("could not parse datetime", caught.exception.reason)
        self.assertFalse(AgentGoal.objects.exists())

    def test_create_goal_clamps_too_soon_check(self):
        first_check = (timezone.now() + timedelta(seconds=30)).isoformat()
        result = self._call(
            "create_agent_goal",
            CreateAgentGoalParams(
                title="Eager", goal="Checks too often.", first_check_at=first_check
            ),
        )
        self.assertIn("Created goal", result)
        goal = AgentGoal.objects.get(conversation=self.conversation)
        self.assertGreaterEqual(
            goal.next_check_at,
            timezone.now() + AgentGoal.MIN_CHECK_INTERVAL - timedelta(seconds=5),
        )

    def test_create_goal_respects_active_limit(self):
        for i in range(AgentGoal.MAX_ACTIVE_PER_CONVERSATION):
            self._goal(title=f"Goal {i}")
        with self.assertRaises(ToolError) as caught:
            self._call(
                "create_agent_goal",
                CreateAgentGoalParams(
                    title="One too many",
                    goal="Overflow.",
                    first_check_at=(timezone.now() + timedelta(hours=1)).isoformat(),
                ),
            )
        self.assertIn("active goals", caught.exception.reason)
        self.assertEqual(
            AgentGoal.objects.count(), AgentGoal.MAX_ACTIVE_PER_CONVERSATION
        )

    def test_create_goal_with_deadline(self):
        result = self._call(
            "create_agent_goal",
            CreateAgentGoalParams(
                title="Deadline goal",
                goal="Finish before the deadline.",
                first_check_at=(timezone.now() + timedelta(hours=1)).isoformat(),
                deadline=(timezone.now() + timedelta(days=30)).isoformat(),
            ),
        )
        self.assertIn("Created goal", result)
        goal = AgentGoal.objects.get(conversation=self.conversation)
        self.assertIsNotNone(goal.deadline)

    # -- list ----------------------------------------------------------------

    def test_list_goals_empty(self):
        result = self._call("list_agent_goals")
        self.assertIn("No active goals", result)

    def test_list_goals(self):
        self._goal(notes="Working notes here.")
        result = self._call("list_agent_goals")
        self.assertIn("Existing goal", result)
        self.assertIn("Working notes here.", result)

    def test_list_goals_includes_mission_brief(self):
        self._goal(
            success_criteria="Lease signed.",
            constraints="Budget under 900 euros.",
            reporting="Only for visits worth booking.",
        )
        result = self._call("list_agent_goals")
        self.assertIn("Lease signed.", result)
        self.assertIn("Budget under 900 euros.", result)
        self.assertIn("Only for visits worth booking.", result)

    def test_list_goals_gives_every_text_whole(self):
        # update_agent_goal replaces these fields, so a bot that rewrites one
        # from a cut copy loses the rest for good.
        fields = ("goal", "success_criteria", "constraints", "reporting", "notes")
        texts = {
            field: f"{field} " + "x" * 3000 + f" end of {field}" for field in fields
        }
        self._goal(**texts)
        outcome = "Visited. " + "y" * 3000 + " end of outcome"
        self._goal(
            status=AgentGoal.Status.COMPLETED,
            outcome=outcome,
            closed_at=timezone.now() - timedelta(days=1),
        )

        result = self._call("list_agent_goals")

        for text in (*texts.values(), outcome):
            self.assertIn(text, result)

    def test_list_goals_includes_recently_closed_with_date(self):
        self._goal(
            title="Finished goal",
            status=AgentGoal.Status.COMPLETED,
            outcome="Lease signed in June.",
            closed_at=timezone.now() - timedelta(days=7),
        )
        result = self._call("list_agent_goals")
        self.assertIn("Finished goal", result)
        self.assertIn("completed", result)
        self.assertIn("closed", result)
        self.assertIn("7 day(s) ago", result)
        self.assertIn("Lease signed in June.", result)

    def test_list_goals_closed_only_still_reports_no_active(self):
        self._goal(
            title="Finished goal",
            status=AgentGoal.Status.COMPLETED,
            outcome="Done.",
            closed_at=timezone.now() - timedelta(days=2),
        )
        result = self._call("list_agent_goals")
        self.assertIn("No active goals", result)
        self.assertIn("Finished goal", result)

    def test_list_goals_drops_closed_beyond_the_recall_window(self):
        self._goal(
            title="Ancient goal",
            status=AgentGoal.Status.COMPLETED,
            outcome="Long done.",
            closed_at=timezone.now()
            - AgentGoal.CLOSED_RECALL_WINDOW
            - timedelta(days=1),
        )
        result = self._call("list_agent_goals")
        self.assertNotIn("Ancient goal", result)

    def test_list_goals_caps_the_closed_section(self):
        for i in range(AgentGoal.CLOSED_RECALL_LIMIT + 3):
            self._goal(
                title=f"Closed {i}",
                status=AgentGoal.Status.COMPLETED,
                outcome="Done.",
                closed_at=timezone.now() - timedelta(days=i + 1),
            )
        result = self._call("list_agent_goals")
        self.assertIn(f"Closed recently ({AgentGoal.CLOSED_RECALL_LIMIT})", result)
        # Ordered newest-first, so the oldest ones fall off the end.
        self.assertIn("Closed 0", result)
        self.assertNotIn(f"Closed {AgentGoal.CLOSED_RECALL_LIMIT + 2}", result)

    def test_list_goals_ignores_closed_goals_of_another_conversation(self):
        other = _make_conversation(self.user, self.bot_user)
        AgentGoal.objects.create(
            conversation=other,
            bot=self.bot_user,
            created_by=self.user,
            title="Elsewhere goal",
            goal="Not this conversation.",
            next_check_at=timezone.now() + timedelta(hours=6),
            status=AgentGoal.Status.COMPLETED,
            outcome="Done.",
            closed_at=timezone.now() - timedelta(days=1),
        )
        result = self._call("list_agent_goals")
        self.assertNotIn("Elsewhere goal", result)

    def test_list_goals_flags_an_overdue_deadline(self):
        self._goal(title="Late goal", deadline=timezone.now() - timedelta(days=3))
        result = self._call("list_agent_goals")
        self.assertIn("Late goal", result)
        self.assertIn("OVERDUE", result)

    def test_list_goals_leaves_a_future_deadline_unflagged(self):
        self._goal(title="On time goal", deadline=timezone.now() + timedelta(days=3))
        result = self._call("list_agent_goals")
        self.assertIn("deadline", result)
        self.assertNotIn("OVERDUE", result)

    # -- update --------------------------------------------------------------

    def test_update_mission_brief(self):
        goal = self._goal()
        result = self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(
                goal_id=goal.uuid,
                success_criteria="Lease signed.",
                constraints="Budget under 900 euros.",
                reporting="Only for visits worth booking.",
            ),
        )
        self.assertIn("Updated goal", result)
        goal.refresh_from_db()
        self.assertEqual(goal.success_criteria, "Lease signed.")
        self.assertEqual(goal.constraints, "Budget under 900 euros.")
        self.assertEqual(goal.reporting, "Only for visits worth booking.")

    def test_update_leaves_unset_brief_fields_untouched(self):
        goal = self._goal(success_criteria="Lease signed.", reporting="Weekly recap.")
        self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(goal_id=goal.uuid, notes="Progress."),
        )
        goal.refresh_from_db()
        self.assertEqual(goal.success_criteria, "Lease signed.")
        self.assertEqual(goal.reporting, "Weekly recap.")

    def test_update_notes_and_next_check(self):
        goal = self._goal()
        next_check = (timezone.now() + timedelta(days=2)).isoformat()
        result = self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(
                goal_id=goal.uuid,
                notes="New findings recorded.",
                next_check_at=next_check,
            ),
        )
        self.assertIn("Updated goal", result)
        goal.refresh_from_db()
        self.assertEqual(goal.notes, "New findings recorded.")
        self.assertGreater(goal.next_check_at, timezone.now() + timedelta(days=1))

    def test_update_accepts_the_datetime_format_the_tools_print(self):
        # list_agent_goals shows "2026-10-04 00:30 (Europe/Paris)"; models echo it back.
        goal = self._goal()
        when = (timezone.now() + timedelta(days=2)).replace(second=0, microsecond=0)
        echoed = when.astimezone(ZoneInfo("Europe/Paris")).strftime(
            "%Y-%m-%d %H:%M (Europe/Paris)"
        )
        result = self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(goal_id=goal.uuid, next_check_at=echoed),
        )
        self.assertIn("Updated goal", result)
        goal.refresh_from_db()
        self.assertEqual(goal.next_check_at, when)

    def test_update_unknown_goal(self):
        with self.assertRaises(ToolError) as caught:
            self._call(
                "update_agent_goal",
                UpdateAgentGoalParams(goal_id=uuid.uuid4(), notes="Nope."),
            )
        self.assertIn("no open goal found", caught.exception.reason)

    def test_update_pause(self):
        goal = self._goal()
        result = self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(goal_id=goal.uuid, status="paused"),
        )
        self.assertIn("Updated goal", result)
        goal.refresh_from_db()
        self.assertEqual(goal.status, AgentGoal.Status.PAUSED)

    def test_update_rejects_closed_status(self):
        goal = self._goal()
        with self.assertRaises(ToolError) as caught:
            self._call(
                "update_agent_goal",
                UpdateAgentGoalParams(goal_id=goal.uuid, status="completed"),
            )
        self.assertIn("status can only be set", caught.exception.reason)
        goal.refresh_from_db()
        self.assertEqual(goal.status, AgentGoal.Status.ACTIVE)

    def test_update_nothing_provided(self):
        goal = self._goal()
        with self.assertRaises(ToolError) as caught:
            self._call("update_agent_goal", UpdateAgentGoalParams(goal_id=goal.uuid))
        self.assertIn("nothing to update", caught.exception.reason)

    def test_update_clamps_next_check(self):
        goal = self._goal()
        result = self._call(
            "update_agent_goal",
            UpdateAgentGoalParams(
                goal_id=goal.uuid,
                next_check_at=(timezone.now() - timedelta(hours=1)).isoformat(),
            ),
        )
        self.assertIn("Updated goal", result)
        goal.refresh_from_db()
        self.assertGreater(goal.next_check_at, timezone.now())

    # -- complete ------------------------------------------------------------

    def test_complete_goal(self):
        goal = self._goal()
        result = self._call(
            "complete_agent_goal",
            CompleteAgentGoalParams(goal_id=goal.uuid, outcome="Mission accomplished."),
        )
        self.assertIn("completed", result)
        goal.refresh_from_db()
        self.assertEqual(goal.status, AgentGoal.Status.COMPLETED)
        self.assertEqual(goal.outcome, "Mission accomplished.")
        self.assertIsNotNone(goal.closed_at)

    def test_abandon_goal(self):
        goal = self._goal()
        result = self._call(
            "complete_agent_goal",
            CompleteAgentGoalParams(
                goal_id=goal.uuid, outcome="No longer relevant.", abandoned=True
            ),
        )
        self.assertIn("abandoned", result)
        goal.refresh_from_db()
        self.assertEqual(goal.status, AgentGoal.Status.ABANDONED)
        self.assertIsNotNone(goal.closed_at)

    def test_complete_unknown_goal(self):
        with self.assertRaises(ToolError) as caught:
            self._call(
                "complete_agent_goal",
                CompleteAgentGoalParams(goal_id=uuid.uuid4(), outcome="Ghost."),
            )
        self.assertIn("no open goal found", caught.exception.reason)

    # -- send_user_message ---------------------------------------------------

    def test_send_user_message_queues_during_checkin(self):
        self.context["agent_checkin"] = True
        result = self._call(
            "send_user_message",
            SendUserMessageParams(message="Found a great listing!"),
        )
        self.assertIn("queued", result)
        self.assertEqual(self.context["agent_messages"], ["Found a great listing!"])

    def test_send_user_message_rejected_in_normal_chat(self):
        # Outside a check-in the reply IS the message - the tool must refuse
        # so the model does not double-send.
        with self.assertRaises(ToolError) as caught:
            self._call(
                "send_user_message",
                SendUserMessageParams(message="Hello there"),
            )
        self.assertIn("chatting with the user", caught.exception.reason)
        self.assertNotIn("agent_messages", self.context)

    def test_send_user_message_requires_content(self):
        self.context["agent_checkin"] = True
        with self.assertRaises(ToolError) as caught:
            self._call("send_user_message", SendUserMessageParams(message="   "))
        self.assertIn("message is required", caught.exception.reason)
        self.assertNotIn("agent_messages", self.context)


# ---------------------------------------------------------------------------
# 6. Prompt Tests
# ---------------------------------------------------------------------------


class AgentGoalPromptTests(TestCase):
    """What a bot is told about goals travels with the goal tools."""

    def test_the_goal_tools_come_with_their_section(self):
        content = AgentGoalToolProvider.instructions
        self.assertIn("## Autonomous goals", content)
        self.assertIn("create_agent_goal", content)
        self.assertIn("send_user_message", content)

    def test_the_section_mentions_the_mission_brief(self):
        content = AgentGoalToolProvider.instructions
        self.assertIn("success_criteria", content)
        self.assertIn("constraints", content)
        self.assertIn("reporting", content)


class AgentGoalCheckInInstructionTests(TestCase):
    """The check-in injection is the only place the agent reads the brief."""

    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot")
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = _make_conversation(self.user, self.bot_user)

    def _instruction(self, **kwargs):
        from workspace.ai.tasks.agent_goals import _build_goal_instruction

        goal = AgentGoal.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            title="Find a flat",
            goal="Track listings in Lyon.",
            next_check_at=timezone.now() + timedelta(hours=1),
            **kwargs,
        )
        return _build_goal_instruction(goal, timezone.get_current_timezone())

    def test_brief_is_injected(self):
        text = self._instruction(
            success_criteria="Lease signed.",
            constraints="Budget under 900 euros.",
            reporting="Only for visits worth booking.",
        )
        self.assertIn("Definition of done: Lease signed.", text)
        self.assertIn("Constraints set by the user: Budget under 900 euros.", text)
        self.assertIn(
            "When the user wants to hear from you: Only for visits worth booking.",
            text,
        )
        self.assertIn("definition of done above", text)
        self.assertIn("respecting the constraints above", text)
        self.assertIn("reporting rule above", text)

    def test_empty_brief_leaves_the_instruction_unqualified(self):
        text = self._instruction()
        self.assertNotIn("Definition of done", text)
        self.assertNotIn("Constraints set by the user", text)
        self.assertNotIn("reporting rule above", text)
        self.assertIn("what the goal says to report", text)

    def test_future_deadline_carries_no_overdue_signal(self):
        text = self._instruction(deadline=timezone.now() + timedelta(days=10))
        self.assertIn("- Deadline:", text)
        self.assertNotIn("OVERDUE", text)
        self.assertNotIn("The deadline passed", text)

    def test_passed_deadline_orders_the_goal_closed(self):
        text = self._instruction(deadline=timezone.now() - timedelta(days=7))
        self.assertIn("OVERDUE by 7 day(s)", text)
        self.assertIn("The deadline passed 7 day(s) ago", text)
        self.assertIn("complete_agent_goal", text)

    def test_deadline_passed_minutes_ago_reads_as_sub_day(self):
        text = self._instruction(deadline=timezone.now() - timedelta(minutes=10))
        self.assertIn("OVERDUE by less than a day", text)
        self.assertIn("The deadline passed less than a day ago", text)
        self.assertNotIn("OVERDUE by 0 day(s)", text)
        self.assertNotIn("The deadline passed 0 day(s) ago", text)

    def test_deadline_passed_over_a_day_ago_counts_full_days(self):
        text = self._instruction(deadline=timezone.now() - timedelta(days=1, hours=3))
        self.assertIn("OVERDUE by 1 day(s)", text)
        self.assertIn("The deadline passed 1 day(s) ago", text)

    def test_no_deadline_carries_no_overdue_signal(self):
        text = self._instruction()
        self.assertNotIn("Deadline", text)
        self.assertNotIn("OVERDUE", text)
