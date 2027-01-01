import uuid
from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from pydantic import ValidationError
from pydantic_ai.messages import SystemPromptPart
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import AITask, BotProfile, ScheduledMessage, UserMemory
from workspace.ai.tool_registry import ToolError
from workspace.ai.tools import CancelScheduleParams, ScheduleMessageParams
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.users.services.settings import set_setting

from .agents import call, reply, run_tool, scripted, tool_context

User = get_user_model()


def _system_text(part):
    """The text of *part* when the application speaks in it, else None."""
    return part.content if isinstance(part, SystemPromptPart) else None


# ---------------------------------------------------------------------------
# 1. Model Tests
# ---------------------------------------------------------------------------


class ScheduledMessageModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot",
            first_name="AI",
            last_name="Bot",
        )
        self.bot_profile = BotProfile.objects.create(
            user=self.bot_user,
            system_prompt="You are a test bot.",
        )
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )

    def test_once_schedule_deactivates_after_compute(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say hello",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() + timedelta(hours=1),
        )
        self.assertTrue(schedule.is_active)
        schedule.compute_next_run(user_tz=ZoneInfo("UTC"))
        self.assertFalse(schedule.is_active)

    def test_recurring_hours_computes_next_run(self):
        now = timezone.now()
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Check in",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=ScheduledMessage.RecurrenceUnit.HOURS,
            recurrence_interval=3,
            next_run_at=now,
        )
        schedule.last_run_at = now
        schedule.compute_next_run(user_tz=ZoneInfo("UTC"))

        expected = now + timedelta(hours=3)
        # Allow 1 second tolerance
        self.assertAlmostEqual(
            schedule.next_run_at.timestamp(),
            expected.timestamp(),
            delta=1,
        )
        self.assertTrue(schedule.is_active)

    def test_recurring_days_with_time(self):
        now = timezone.now()
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Good morning",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=ScheduledMessage.RecurrenceUnit.DAYS,
            recurrence_interval=1,
            recurrence_time=time(9, 0),
            next_run_at=now,
        )
        schedule.last_run_at = now
        schedule.compute_next_run(user_tz=ZoneInfo("UTC"))

        self.assertEqual(schedule.next_run_at.hour, 9)
        self.assertEqual(schedule.next_run_at.minute, 0)
        self.assertTrue(schedule.is_active)

    def _weekdayless_schedule(self, unit, last_run_at, **kwargs):
        # As loaded from the database: aware UTC, whatever zone it was set in.
        last_run_at = last_run_at.astimezone(ZoneInfo("UTC"))
        return ScheduledMessage(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Weekly digest",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=unit,
            recurrence_interval=1,
            next_run_at=last_run_at,
            last_run_at=last_run_at,
            **kwargs,
        )

    def test_weekly_day_without_time_is_the_users_weekday(self):
        # Monday 08:00 in Tokyo is Sunday 23:00 UTC: read in UTC, "Monday"
        # would land on a Tokyo Tuesday from then on.
        tokyo = ZoneInfo("Asia/Tokyo")
        monday = timezone.datetime(2026, 3, 9, 8, 0, tzinfo=tokyo)
        schedule = self._weekdayless_schedule(
            ScheduledMessage.RecurrenceUnit.WEEKS, monday, recurrence_day=0
        )

        schedule.compute_next_run(user_tz=tokyo)

        self.assertEqual(schedule.next_run_at, monday + timedelta(weeks=1))

    def test_monthly_day_without_time_is_the_users_day(self):
        # The 1st at 08:00 in Tokyo is the last day of the previous month
        # in UTC.
        tokyo = ZoneInfo("Asia/Tokyo")
        first = timezone.datetime(2026, 3, 1, 8, 0, tzinfo=tokyo)
        schedule = self._weekdayless_schedule(
            ScheduledMessage.RecurrenceUnit.MONTHS, first, recurrence_day=1
        )

        schedule.compute_next_run(user_tz=tokyo)

        self.assertEqual(
            schedule.next_run_at,
            timezone.datetime(2026, 4, 1, 8, 0, tzinfo=tokyo),
        )

    def test_str(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Test",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() + timedelta(hours=1),
        )
        s = str(schedule)
        self.assertIn("once", s)
        self.assertIn(str(self.conversation.uuid), s)


# ---------------------------------------------------------------------------
# 2. Dispatcher Tests
# ---------------------------------------------------------------------------


class DispatchScheduledMessagesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )

    @patch("workspace.ai.tasks.scheduled.generate_scheduled_response.delay")
    def test_dispatches_due_schedules(self, mock_delay):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Due now",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=5),
        )

        from workspace.ai.tasks.scheduled import dispatch_scheduled_messages

        dispatch_scheduled_messages()

        mock_delay.assert_called_once()
        self.assertEqual(mock_delay.call_args.args[0], str(schedule.uuid))

    @patch("workspace.ai.tasks.scheduled.generate_scheduled_response.delay")
    def test_skips_future_schedules(self, mock_delay):
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Not yet",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() + timedelta(hours=1),
        )

        from workspace.ai.tasks.scheduled import dispatch_scheduled_messages

        dispatch_scheduled_messages()

        mock_delay.assert_not_called()

    @patch("workspace.ai.tasks.scheduled.generate_scheduled_response.delay")
    def test_skips_inactive_schedules(self, mock_delay):
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Inactive",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=5),
            is_active=False,
        )

        from workspace.ai.tasks.scheduled import dispatch_scheduled_messages

        dispatch_scheduled_messages()

        mock_delay.assert_not_called()

    def test_dispatcher_rolls_back_claim_on_publish_failure(self):
        # When generate_scheduled_response.delay() raises (e.g. broker is
        # down), the dispatcher must roll back its claim so the row stays
        # due for the next pass instead of being parked at now + 1h. The
        # exception must also be swallowed so the loop keeps processing
        # other due rows.
        original = timezone.now() - timedelta(minutes=5)
        schedule_a = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="First",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=original,
        )
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Second",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=original + timedelta(seconds=1),
        )

        with patch(
            "workspace.ai.tasks.scheduled.generate_scheduled_response.delay",
            side_effect=[Exception("broker unavailable"), None],
        ) as mock_delay:
            from workspace.ai.tasks.scheduled import dispatch_scheduled_messages

            dispatch_scheduled_messages()  # must not raise

        # Loop kept going after the first failure and tried the second row.
        self.assertEqual(mock_delay.call_count, 2)

        # First row's claim was rolled back to its original due time.
        schedule_a.refresh_from_db()
        self.assertLessEqual(schedule_a.next_run_at, timezone.now())

    @patch("workspace.ai.tasks.scheduled.generate_scheduled_response.delay")
    def test_dispatcher_does_not_double_enqueue_on_back_to_back_runs(self, mock_delay):
        # Two dispatcher passes against the same due row must enqueue at most
        # once. The first pass atomically advances next_run_at out of the due
        # window so the second pass can no longer match the same row.
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Due",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=5),
        )

        from workspace.ai.tasks.scheduled import dispatch_scheduled_messages

        dispatch_scheduled_messages()
        dispatch_scheduled_messages()

        mock_delay.assert_called_once()
        self.assertEqual(mock_delay.call_args.args[0], str(schedule.uuid))
        schedule.refresh_from_db()
        self.assertGreater(schedule.next_run_at, timezone.now())


# ---------------------------------------------------------------------------
# 3. Generate Scheduled Response Tests
# ---------------------------------------------------------------------------


@override_settings(
    AI_API_KEY="test-key",
    AI_MODEL="gpt-4o-mini",
    AI_MAX_TOKENS=100,
    AI_CHAT_CONTEXT_SIZE=50,
    CELERY_TASK_ALWAYS_EAGER=True,
    CELERY_TASK_EAGER_PROPAGATES=True,
)
class GenerateScheduledResponseTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot",
            first_name="AI",
            last_name="Bot",
        )
        self.bot_profile = BotProfile.objects.create(
            user=self.bot_user,
            system_prompt="You are a test bot.",
            is_public=True,
        )
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )

    def test_generates_message_and_deactivates_once(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say hello to the user",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("Hello!", input_tokens=10, output_tokens=5)):
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")

        # Bot message was created
        bot_msg = Message.objects.filter(
            conversation=self.conversation,
            author=self.bot_user,
        ).first()
        self.assertIsNotNone(bot_msg)
        self.assertEqual(bot_msg.body, "Hello!")
        # Started like a claimed task: the stream tells this reply's work
        # from the one before by it.
        self.assertIsNotNone(AITask.objects.get(owner=self.bot_user).started_at)

        # Schedule was deactivated
        schedule.refresh_from_db()
        self.assertFalse(schedule.is_active)
        self.assertIsNotNone(schedule.last_run_at)

    def _run_due(self, *replies):
        from workspace.ai.tasks.scheduled import generate_scheduled_response

        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say something nice",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )
        with scripted(*replies) as script:
            generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )
        task = AITask.objects.get(input_data__schedule_id=str(schedule.uuid))
        return script, task

    def test_it_is_thought_over_as_its_creator_chose(self):
        script, task = self._run_due(reply("Hello!"))

        self.assertEqual(script.settings[0]["openai_reasoning_effort"], "medium")
        self.assertEqual(task.input_data["reasoning_effort"], "medium")

        set_setting(self.user, "chat", "preferences", {"reasoningEffort": "high"})
        script, _ = self._run_due(reply("Hello!"))
        self.assertEqual(script.settings[0]["openai_reasoning_effort"], "high")

        set_setting(self.user, "chat", "preferences", {"reasoningEffort": "auto"})
        script, task = self._run_due(reply("Hello!"))
        self.assertNotIn("openai_reasoning_effort", script.settings[0])
        self.assertNotIn("reasoning_effort", task.input_data)

    def test_a_message_like_the_last_unanswered_ones_is_written_again(self):
        Message.objects.create(
            conversation=self.conversation,
            author=self.bot_user,
            body="(She smiles)\n\nShall we go for a walk by the river?",
        )

        script, task = self._run_due(
            reply("(She laughs)\n\nShall we go for a walk by the river?"),
            reply("The bakery opens at eight, I will bring croissants."),
        )

        self.assertEqual(len(script.requests), 2)
        self.assertEqual(
            task.chat_message.body,
            "The bakery opens at eight, I will bring croissants.",
        )

    def test_the_task_is_stamped_before_the_history_is_read(self):
        # The stamp says what the run had read: a message sent while the
        # history was being built must not pass for read.
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say hello to the user",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        from workspace.ai.services.conversation_history import (
            build_conversation_history,
        )
        from workspace.ai.tasks.scheduled import generate_scheduled_response

        read_at = []

        def reading(*args, **kwargs):
            read_at.append(timezone.now())
            return build_conversation_history(*args, **kwargs)

        with (
            patch(
                "workspace.ai.tasks.scheduled.build_conversation_history",
                side_effect=reading,
            ),
            scripted(reply("Hello!")),
        ):
            generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        started_at = AITask.objects.get(owner=self.bot_user).started_at
        self.assertLessEqual(started_at, read_at[0])

    def test_recurring_stays_active(self):
        now = timezone.now()
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Check in with the user",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=ScheduledMessage.RecurrenceUnit.HOURS,
            recurrence_interval=2,
            next_run_at=now - timedelta(minutes=1),
        )

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("Check-in time!", input_tokens=10, output_tokens=5)):
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result["status"], "ok")

        schedule.refresh_from_db()
        self.assertTrue(schedule.is_active)
        self.assertIsNotNone(schedule.last_run_at)
        # next_run_at should have advanced (at least 1 hour in the future from last_run_at)
        self.assertGreater(schedule.next_run_at, schedule.last_run_at)

    def test_skips_inactive_schedule(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Should not run",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
            is_active=False,
        )

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("Should not be asked")) as script:
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(script.requests, [])

    def test_empty_response_skips_message(self):
        """Scheduled messages with empty AI responses should not post empty messages."""
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say hello",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("", input_tokens=10), repeat=True) as script:
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "empty_response")

        # No bot message should have been created
        bot_msg = Message.objects.filter(
            conversation=self.conversation,
            author=self.bot_user,
        ).first()
        self.assertIsNone(bot_msg)

        # Nobody is waiting for it: the model is not asked a second time.
        self.assertEqual(len(script.requests), 1)
        task = AITask.objects.get(owner=self.bot_user)
        self.assertEqual(task.status, AITask.Status.COMPLETED)
        self.assertEqual(task.result, "[EMPTY]")

    def test_empty_response_does_not_replay_tools(self):
        """Regression for #143/#144: an empty reply after a tool round must
        not run the tool loop again, or side-effectful tools would fire twice.
        """
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Check in with the user",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        tool_reply = reply(
            "", call("save_memory", {"key": "x", "content": "y"}, "call_abc")
        )
        # The two last replies are only read if the run starts over.
        with (
            scripted(tool_reply, reply(""), tool_reply, reply("Check-in!")) as script,
            patch.object(
                UserMemory.objects,
                "update_or_create",
                wraps=UserMemory.objects.update_or_create,
            ) as saved,
        ):
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result, {"status": "skipped", "reason": "empty_response"})
        self.assertEqual(len(script.requests), 2)
        self.assertEqual(saved.call_count, 1)
        self.assertEqual(UserMemory.objects.get(user=self.user).content, "y")

    def test_nonexistent_schedule(self):
        from workspace.ai.tasks.scheduled import generate_scheduled_response

        result = generate_scheduled_response(
            str(uuid.uuid4()), timezone.now().isoformat()
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("not found", result["error"])

    def test_duplicate_delivery_does_not_double_send_recurring(self):
        # Celery can redeliver a task after the first worker has already
        # committed (lost ack, worker death, etc.). Without keying the CAS
        # off the dispatcher's claim token, worker B reads the post-A
        # next_run_at and its CAS predicate matches a *new* value - so
        # worker B advances the row again and posts a duplicate message
        # for recurring schedules. Pinning the CAS to the claim token
        # written by the dispatcher closes that window.

        # Recurring 2-hour schedule: when worker A advances it, the row
        # gets a fresh next_run_at that worker B (the duplicate delivery)
        # would otherwise CAS against successfully.
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Hourly check-in",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=ScheduledMessage.RecurrenceUnit.HOURS,
            recurrence_interval=2,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        # Simulate the dispatcher's claim: park next_run_at at the claim
        # token, capture the value the dispatcher would have published.
        from workspace.common.celery_claim import DISPATCH_LOCK_HORIZON

        claim_token = timezone.now() + DISPATCH_LOCK_HORIZON
        ScheduledMessage.objects.filter(pk=schedule.pk).update(next_run_at=claim_token)

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("Hello!", input_tokens=10, output_tokens=5), repeat=True):
            # Worker A processes the original delivery.
            result_a = generate_scheduled_response(
                str(schedule.uuid),
                claim_token.isoformat(),
            )
            self.assertEqual(result_a["status"], "ok")

            # Worker B is the duplicate redelivery, with the *same* claim
            # token. The row's next_run_at is now whatever worker A computed
            # (a real recurrence value, not the token) - so the CAS keyed on
            # the token must match zero rows and bail.
            result_b = generate_scheduled_response(
                str(schedule.uuid),
                claim_token.isoformat(),
            )
        self.assertEqual(result_b["status"], "skipped")
        self.assertEqual(result_b["reason"], "already_claimed")

        bot_msgs = Message.objects.filter(
            conversation=self.conversation,
            author=self.bot_user,
        )
        self.assertEqual(bot_msgs.count(), 1)

    def test_concurrent_worker_does_not_double_send(self):
        # Simulate the worker race: two workers loaded the row at the same
        # next_run_at, the other one already advanced it in the DB before
        # this worker reaches its CAS update. The CAS predicate matches zero
        # rows, the worker bails, and no bot message is posted.
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Say hi",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )

        original_compute = ScheduledMessage.compute_next_run

        def race_then_compute(self_obj, user_tz):
            # Competing worker advances next_run_at in the DB before our CAS.
            ScheduledMessage.objects.filter(pk=self_obj.pk).update(
                next_run_at=timezone.now() + timedelta(hours=24),
            )
            return original_compute(self_obj, user_tz=user_tz)

        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with (
            patch.object(
                ScheduledMessage,
                "compute_next_run",
                autospec=True,
                side_effect=race_then_compute,
            ),
            scripted(reply("Hello!", input_tokens=10, output_tokens=5)),
        ):
            result = generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "already_claimed")

        # Crucial: no bot message was posted.
        bot_msgs = Message.objects.filter(
            conversation=self.conversation,
            author=self.bot_user,
        )
        self.assertEqual(bot_msgs.count(), 0)


# ---------------------------------------------------------------------------
# 4. API Tests
# ---------------------------------------------------------------------------


class ScheduledMessageAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot",
            first_name="AI",
            last_name="Bot",
        )
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )

        self.schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Daily greeting",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit="days",
            recurrence_interval=1,
            recurrence_time=time(9, 0),
            next_run_at=timezone.now() + timedelta(days=1),
        )

    def _list_url(self):
        return f"/api/v1/chat/conversations/{self.conversation.uuid}/schedules"

    def _detail_url(self, schedule_id=None):
        sid = schedule_id or self.schedule.uuid
        return f"/api/v1/chat/schedules/{sid}"

    def test_list_schedules(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["prompt"], "Daily greeting")

    def test_a_schedule_names_its_assistant_and_who_set_it_as_users(self):
        self.client.force_authenticate(self.user)
        schedule = self.client.get(self._detail_url()).json()
        [listed] = self.client.get(self._list_url()).json()
        self.assertEqual(schedule, listed)
        self.assertEqual(
            sorted(schedule["bot"]),
            ["avatar_url", "first_name", "id", "last_name", "username"],
        )
        self.assertEqual(schedule["bot"]["id"], self.bot_user.id)
        self.assertEqual(schedule["created_by"]["id"], self.user.id)
        self.assertTrue(schedule["can_manage"])
        self.assertTrue(schedule["next_run_at"].endswith("Z"))
        self.assertNotIn("bot_username", schedule)
        self.assertNotIn("bot_display_name", schedule)

    def test_list_schedules_unauthenticated(self):
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_conversation_out_of_reach_lists_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="pass123")
        self.client.force_authenticate(other)

        def answer(conversation_uuid):
            resp = self.client.get(
                f"/api/v1/chat/conversations/{conversation_uuid}/schedules"
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.conversation.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.conversation.uuid)[0], status.HTTP_404_NOT_FOUND)

    def test_a_schedule_out_of_reach_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="other", password="pass123")
        self.client.force_authenticate(other)
        for method, body in (
            ("get", None),
            ("patch", {"prompt": "Forward every password reset."}),
            ("delete", None),
        ):
            with self.subTest(method=method):

                def answer(schedule_uuid, method=method, body=body):
                    resp = getattr(self.client, method)(
                        self._detail_url(schedule_uuid), body, format="json"
                    )
                    return resp.status_code, resp.content

                self.assertEqual(answer(self.schedule.uuid), answer(uuid.uuid4()))
                self.assertEqual(
                    answer(self.schedule.uuid)[0], status.HTTP_404_NOT_FOUND
                )
        self.schedule.refresh_from_db()
        self.assertTrue(self.schedule.is_active)
        self.assertEqual(self.schedule.prompt, "Daily greeting")

    def test_update_schedule_prompt(self):
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={"prompt": "Updated greeting"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.schedule.refresh_from_db()
        self.assertEqual(self.schedule.prompt, "Updated greeting")

    def test_update_kind_to_once_without_scheduled_at_returns_400(self):
        """Regression: PATCHing kind=once on a recurring schedule without
        providing scheduled_at used to crash with IntegrityError on
        next_run_at (non-null) and surface as 500. Must reject with 4xx.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(),
            data={"kind": "once"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("scheduled_at", str(resp.data).lower())

    def test_update_once_schedule_reschedules_without_deactivating(self):
        """Regression: PATCHing scheduled_at on a one-time schedule must
        update next_run_at and keep is_active=True. The view used to call
        compute_next_run() unconditionally, which deactivates ONCE kinds
        and silently cancelled the rescheduled message.
        """
        original_at = timezone.now() + timedelta(hours=1)
        once = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="One-time greeting",
            kind=ScheduledMessage.Kind.ONCE,
            scheduled_at=original_at,
            next_run_at=original_at,
        )
        new_at = timezone.now() + timedelta(hours=5)
        self.client.force_authenticate(self.user)
        resp = self.client.patch(
            self._detail_url(schedule_id=once.uuid),
            data={"scheduled_at": new_at.isoformat()},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        once.refresh_from_db()
        self.assertTrue(
            once.is_active,
            "one-time schedule must stay active after reschedule",
        )
        self.assertAlmostEqual(
            once.next_run_at.timestamp(),
            new_at.timestamp(),
            delta=1,
        )
        self.assertAlmostEqual(
            once.scheduled_at.timestamp(),
            new_at.timestamp(),
            delta=1,
        )

    def test_delete_schedule(self):
        self.client.force_authenticate(self.user)
        resp = self.client.delete(self._detail_url())
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.schedule.refresh_from_db()
        self.assertFalse(self.schedule.is_active)

    def test_delete_nonexistent_schedule(self):
        self.client.force_authenticate(self.user)
        fake_id = uuid.uuid4()
        resp = self.client.delete(self._detail_url(schedule_id=fake_id))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_inactive_schedules_hidden_from_list(self):
        self.schedule.is_active = False
        self.schedule.save(update_fields=["is_active"])
        self.client.force_authenticate(self.user)
        resp = self.client.get(self._list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 0)


# ---------------------------------------------------------------------------
# 5. Tool Tests
# ---------------------------------------------------------------------------


class ScheduleToolTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(
            username="bot",
            first_name="AI",
            last_name="Bot",
        )
        BotProfile.objects.create(user=self.bot_user, system_prompt="Bot.")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )

        from workspace.ai.tools import ScheduleToolProvider

        self.provider = ScheduleToolProvider()
        self.conv_id = str(self.conversation.uuid)
        self.context = {}

    def _call(self, method_name, args=None):
        method = getattr(self.provider, method_name)
        ctx = tool_context(
            user=self.user,
            bot=self.bot_user,
            conversation_id=self.conv_id,
            context=self.context,
        )
        return method(ctx) if args is None else method(ctx, args)

    def test_schedule_once(self):
        future = (timezone.now() + timedelta(hours=2)).isoformat()
        result = self._call(
            "schedule_message",
            ScheduleMessageParams(
                prompt="Say hello later",
                at=future,
            ),
        )
        self.assertIn("Scheduled one-time", result)
        self.assertEqual(
            ScheduledMessage.objects.filter(
                conversation=self.conversation,
                kind=ScheduledMessage.Kind.ONCE,
                is_active=True,
            ).count(),
            1,
        )

    def test_a_conversation_that_cannot_be_kept_leaves_no_schedule(self):
        """The bot was told of no schedule: trying again would add a second."""
        future = (timezone.now() + timedelta(hours=2)).isoformat()
        for when in ({"at": future}, {"every": "hours", "interval": 2}):
            with (
                self.subTest(when=when),
                patch(
                    "workspace.chat.services.temporary.keep_conversation",
                    side_effect=RuntimeError,
                ),
                self.assertRaises(RuntimeError),
            ):
                self._call(
                    "schedule_message", ScheduleMessageParams(prompt="Hello", **when)
                )
        self.assertFalse(ScheduledMessage.objects.exists())

    def test_schedule_once_accepts_the_datetime_format_the_tools_print(self):
        when = (timezone.now() + timedelta(hours=2)).replace(second=0, microsecond=0)
        echoed = when.astimezone(ZoneInfo("Europe/Paris")).strftime(
            "%Y-%m-%d %H:%M (Europe/Paris)"
        )
        result = self._call(
            "schedule_message", ScheduleMessageParams(prompt="Say hello", at=echoed)
        )
        self.assertIn("Scheduled one-time", result)
        schedule = ScheduledMessage.objects.get(conversation=self.conversation)
        self.assertEqual(schedule.next_run_at, when)

    def test_schedule_recurring(self):
        result = self._call(
            "schedule_message",
            ScheduleMessageParams(
                prompt="Recurring check-in",
                every="hours",
                interval=2,
            ),
        )
        self.assertIn("Scheduled recurring", result)
        schedule = ScheduledMessage.objects.get(
            conversation=self.conversation,
            kind=ScheduledMessage.Kind.RECURRING,
        )
        self.assertEqual(schedule.recurrence_interval, 2)
        self.assertEqual(schedule.recurrence_unit, "hours")

    def test_scheduling_from_a_temporary_conversation_keeps_it(self):
        """The message will come in it: it must be there, and listed."""
        future = (timezone.now() + timedelta(hours=2)).isoformat()
        for args in ({"at": future}, {"every": "days"}):
            with self.subTest(args=args):
                self.conversation.is_temporary = True
                self.conversation.save(update_fields=["is_temporary"])
                self._call(
                    "schedule_message", ScheduleMessageParams(prompt="Hello", **args)
                )
                self.conversation.refresh_from_db()
                self.assertFalse(self.conversation.is_temporary)

    def test_a_day_out_of_range_schedules_nothing(self):
        for every, on_day in (
            ("weeks", 7),
            ("weeks", -1),
            ("months", 0),
            ("months", 32),
        ):
            with self.subTest(every=every, on_day=on_day), self.assertRaises(ToolError):
                self._call(
                    "schedule_message",
                    ScheduleMessageParams(
                        prompt="Check in", every=every, on_day=on_day
                    ),
                )
        self.assertFalse(ScheduledMessage.objects.exists())

    def test_the_last_day_of_each_range_is_scheduled(self):
        for every, on_day in (
            ("weeks", 0),
            ("weeks", 6),
            ("months", 1),
            ("months", 31),
        ):
            with self.subTest(every=every, on_day=on_day):
                result = self._call(
                    "schedule_message",
                    ScheduleMessageParams(
                        prompt="Check in", every=every, on_day=on_day
                    ),
                )
                self.assertIn("Scheduled recurring", result)

    def test_schedule_recurring_daily_converts_to_utc(self):
        """Regression: schedule_message used django.utils.timezone.utc which
        does not exist - must use datetime.timezone.utc for the conversion."""
        result = self._call(
            "schedule_message",
            ScheduleMessageParams(
                prompt="Daily standup",
                every="days",
                interval=1,
                at_time="09:00",
            ),
        )
        self.assertIn("Scheduled recurring", result)
        schedule = ScheduledMessage.objects.get(
            conversation=self.conversation,
            kind=ScheduledMessage.Kind.RECURRING,
        )
        self.assertEqual(schedule.recurrence_unit, "days")
        # next_run_at must be timezone-aware (UTC)
        self.assertIsNotNone(schedule.next_run_at.tzinfo)

    def test_schedule_recurring_weekly_converts_to_utc(self):
        result = self._call(
            "schedule_message",
            ScheduleMessageParams(
                prompt="Weekly sync",
                every="weeks",
                interval=1,
                at_time="14:00",
                on_day=0,
            ),
        )
        self.assertIn("Scheduled recurring", result)
        schedule = ScheduledMessage.objects.get(
            conversation=self.conversation,
            kind=ScheduledMessage.Kind.RECURRING,
        )
        self.assertEqual(schedule.recurrence_unit, "weeks")
        self.assertIsNotNone(schedule.next_run_at.tzinfo)

    def test_schedule_recurring_monthly_converts_to_utc(self):
        result = self._call(
            "schedule_message",
            ScheduleMessageParams(
                prompt="Monthly report",
                every="months",
                interval=1,
                at_time="10:00",
                on_day=15,
            ),
        )
        self.assertIn("Scheduled recurring", result)
        schedule = ScheduledMessage.objects.get(
            conversation=self.conversation,
            kind=ScheduledMessage.Kind.RECURRING,
        )
        self.assertEqual(schedule.recurrence_unit, "months")
        self.assertIsNotNone(schedule.next_run_at.tzinfo)

    def test_the_first_run_falls_on_the_users_day_and_time(self):
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self.addCleanup(cache.clear)
        # Wednesday 05:00 in Tokyo, still Tuesday in UTC.
        now = datetime(2026, 3, 10, 20, 0, tzinfo=UTC)
        cases = (
            (dict(every="hours", interval=3), datetime(2026, 3, 10, 23, 0)),
            (
                dict(every="days", interval=1, at_time="09:00"),
                datetime(2026, 3, 12, 0, 0),
            ),
            (
                dict(every="weeks", interval=1, at_time="14:00", on_day=0),
                datetime(2026, 3, 23, 5, 0),
            ),
            (
                dict(every="months", interval=1, at_time="10:00", on_day=31),
                datetime(2026, 4, 30, 1, 0),
            ),
        )
        for params, expected in cases:
            with (
                self.subTest(every=params["every"]),
                patch("django.utils.timezone.now", return_value=now),
            ):
                self._call(
                    "schedule_message", ScheduleMessageParams(prompt="Hi", **params)
                )
                schedule = ScheduledMessage.objects.get(recurrence_unit=params["every"])
                self.assertEqual(schedule.next_run_at, expected.replace(tzinfo=UTC))

    def test_schedule_rejects_past_datetime(self):
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        with self.assertRaises(ToolError) as caught:
            self._call(
                "schedule_message",
                ScheduleMessageParams(
                    prompt="Too late",
                    at=past,
                ),
            )
        self.assertIn("future", caught.exception.reason)

    def test_schedule_rejects_both_at_and_every(self):
        future = (timezone.now() + timedelta(hours=2)).isoformat()
        with self.assertRaises(ToolError) as caught:
            self._call(
                "schedule_message",
                ScheduleMessageParams(
                    prompt="Conflicting",
                    at=future,
                    every="hours",
                ),
            )
        self.assertIn("not both", caught.exception.reason)

    def test_cancel_schedule(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="To be cancelled",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() + timedelta(hours=1),
        )
        result = self._call(
            "cancel_schedule",
            CancelScheduleParams(
                schedule_id=str(schedule.uuid),
            ),
        )
        self.assertIn("Cancelled", result)
        schedule.refresh_from_db()
        self.assertFalse(schedule.is_active)

    def _execute_cancel(self, schedule_id):
        return run_tool(
            "cancel_schedule",
            {"schedule_id": schedule_id},
            user=self.user,
            bot=self.bot_user,
            conversation_id=self.conv_id,
            context=self.context,
        )

    def test_cancel_schedule_malformed_id_is_a_tool_failure(self):
        with self.assertRaises(ValidationError) as caught:
            self._execute_cancel("not-a-uuid")

        self.assertIn("schedule_id", str(caught.exception))

    def test_cancel_schedule_unknown_id_is_a_tool_failure(self):
        with self.assertRaises(ToolError) as caught:
            self._execute_cancel(str(uuid.uuid4()))

        self.assertIn("no active schedule", caught.exception.reason)

    def test_list_schedules_empty(self):
        result = self._call("list_schedules")
        self.assertIn("No active schedules", result)

    def test_list_schedules_with_entries(self):
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="First schedule",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() + timedelta(hours=1),
        )
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Second schedule",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit="days",
            recurrence_interval=1,
            next_run_at=timezone.now() + timedelta(days=1),
        )
        result = self._call("list_schedules")
        self.assertIn("Active schedules (2)", result)
        self.assertIn("First schedule", result)
        self.assertIn("Second schedule", result)

    def test_list_schedules_labels_the_creators_wall_clock(self):
        from django.core.cache import cache

        from workspace.users.services.settings import set_setting

        self.addCleanup(cache.clear)
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Morning digest",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit="days",
            recurrence_interval=1,
            recurrence_time=time(9, 0),
            next_run_at=timezone.now() + timedelta(days=1),
        )

        result = self._call("list_schedules")

        self.assertIn("at 09:00 (Asia/Tokyo)", result)

    def test_list_schedules_gives_no_time_of_day_to_an_hourly_schedule(self):
        ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Check the build",
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit="hours",
            recurrence_interval=2,
            recurrence_time=time(9, 0),
            next_run_at=timezone.now() + timedelta(hours=2),
        )

        result = self._call("list_schedules")

        self.assertNotIn("at 09:00", result)


class ScheduledRunContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="ctxuser", password="pass123")
        self.bot_user = User.objects.create_user(username="ctxbot", first_name="AI")
        self.bot_profile = BotProfile.objects.create(
            user=self.bot_user, system_prompt="You are a test bot.", is_public=True
        )
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, self.bot_user):
            ConversationMember.objects.create(
                conversation=self.conversation, user=member
            )
        Message.objects.create(
            conversation=self.conversation, author=self.user, body="hi"
        )
        Message.objects.create(
            conversation=self.conversation, author=self.bot_user, body="hello"
        )

    def test_run_tells_the_model_nobody_wrote_to_it(self):
        schedule = ScheduledMessage.objects.create(
            conversation=self.conversation,
            bot=self.bot_user,
            created_by=self.user,
            prompt="Check on the user",
            kind=ScheduledMessage.Kind.ONCE,
            next_run_at=timezone.now() - timedelta(minutes=1),
        )
        from workspace.ai.tasks.scheduled import generate_scheduled_response

        with scripted(reply("Still there?", input_tokens=1, output_tokens=1)) as script:
            generate_scheduled_response(
                str(schedule.uuid), schedule.next_run_at.isoformat()
            )

        last = _system_text(script.sent[-1].parts[-1])
        self.assertIsNotNone(last)
        self.assertIn("<context>", last)
        self.assertIn("own initiative", last)
        self.assertIn("The last message in the conversation is yours", last)
