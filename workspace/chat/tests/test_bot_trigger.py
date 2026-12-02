from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from workspace.ai.events import STREAM
from workspace.ai.models import AITask, BotProfile
from workspace.ai.sse_provider import AIStreamSSEProvider
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.core.sse_registry import read_user_events

User = get_user_model()


@patch("workspace.notifications.tasks.send_push_notification.delay")
@patch("workspace.ai.tasks.chat.generate_chat_response.delay")
class BotReplyDispatchTests(APITestCase):
    """A message to a bot records the reply as under way before it is queued.

    The worker used to create the row when it started, so while the job
    waited in the queue nothing said a reply was coming: a stream opening in
    that window announced no generation and lowered the typing bubble the
    sender had just raised.
    """

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="erin", password="pw")
        self.bot = User.objects.create_user(username="helper", password="pw")
        BotProfile.objects.create(user=self.bot, system_prompt="x", is_public=True)
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, self.bot):
            ConversationMember.objects.create(
                conversation=self.conversation, user=member
            )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f"/api/v1/chat/conversations/{self.conversation.uuid}/messages"

    def tearDown(self):
        cache.clear()

    def _send(self):
        return self.client.post(self.url, {"body": "hello"}, format="json")

    def test_the_reply_is_pending_before_the_worker_picks_it_up(
        self, mock_delay, _push
    ):
        resp = self._send()

        self.assertEqual(resp.status_code, 201)
        task = AITask.objects.get(owner=self.bot, task_type=AITask.TaskType.CHAT)
        self.assertEqual(task.status, AITask.Status.PENDING)
        self.assertEqual(
            task.input_data,
            {
                "conversation_id": str(self.conversation.uuid),
                "message_id": resp.json()["uuid"],
            },
        )
        mock_delay.assert_called_once_with(str(task.uuid))

    def test_a_stream_opening_while_the_reply_is_queued_announces_it(
        self, _delay, _push
    ):
        self._send()

        events = AIStreamSSEProvider(self.user, None).get_initial_events()

        self.assertEqual(
            [(event["type"], event["data"], resume) for event, resume in events],
            [
                (
                    "ai.generation.started",
                    {"conversation": str(self.conversation.uuid)},
                    None,
                )
            ],
        )

    def _generations_told(self):
        entries, _cursor = read_user_events(STREAM, self.user.pk, 0)
        return [(event["type"], event["data"]) for _seq, event in entries]

    def test_the_sender_is_told_the_reply_started(self, _delay, _push):
        with self.captureOnCommitCallbacks(execute=True):
            self._send()

        self.assertEqual(
            self._generations_told(),
            [("ai.generation.started", {"conversation": str(self.conversation.uuid)})],
        )

    def test_a_reply_that_cannot_be_queued_is_told_as_over(self, mock_delay, _push):
        mock_delay.side_effect = ConnectionError("broker down")

        with self.captureOnCommitCallbacks(execute=True):
            self._send()

        about_it = {"conversation": str(self.conversation.uuid)}
        self.assertEqual(
            self._generations_told(),
            [("ai.generation.started", about_it), ("ai.generation.finished", about_it)],
        )

    def test_a_reply_that_cannot_be_queued_is_not_left_under_way(
        self, mock_delay, _push
    ):
        mock_delay.side_effect = ConnectionError("broker down")

        resp = self._send()

        self.assertEqual(resp.status_code, 201)
        self.assertTrue(Message.objects.filter(author=self.user).exists())
        task = AITask.objects.get(owner=self.bot)
        self.assertEqual(task.status, AITask.Status.FAILED)
        self.assertIsNotNone(task.completed_at)

    def test_no_bot_no_task(self, mock_delay, _push):
        ConversationMember.objects.filter(user=self.bot).delete()

        self._send()

        self.assertFalse(AITask.objects.exists())
        mock_delay.assert_not_called()

    def test_a_bot_that_has_left_gets_no_task(self, mock_delay, _push):
        ConversationMember.objects.filter(user=self.bot).update(left_at=timezone.now())

        self._send()

        self.assertFalse(AITask.objects.exists())

    def test_a_bot_does_not_answer_its_own_message(self, mock_delay, _push):
        self.client.force_authenticate(self.bot)

        self.assertEqual(self._send().status_code, 201)

        self.assertFalse(AITask.objects.exists())
