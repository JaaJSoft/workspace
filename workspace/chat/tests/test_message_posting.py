"""Side effects of posting a chat message, per entry point.

Posting a message is five effects, not one: the row, the unread counters,
the conversation bump, the event told to its people and the notification
pipeline.
These tests pin the full set down at each entry point so no site can quietly
implement four out of five again.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient, APITestCase

from workspace.ai.models import AITask, BotProfile
from workspace.ai.prompts.base import prompt
from workspace.ai.services.bot_runs import run_bot
from workspace.ai.services.responses import post_bot_message
from workspace.ai.tests.agents import reply, scripted
from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageInteraction,
)
from workspace.chat.services.posting import post_message
from workspace.chat.tests.stream import envelopes, told
from workspace.core.events import user_summary
from workspace.notifications.models import Notification

User = get_user_model()


class MessagePostingMixin:
    """A group with an author, two human members and a bot."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.author = User.objects.create_user(username="author", password="p")
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.bot = User.objects.create_user(username="bot", password="p")
        BotProfile.objects.create(user=self.bot)

        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="Team",
            created_by=self.author,
        )
        for u in (self.author, self.alice, self.bob, self.bot):
            ConversationMember.objects.create(conversation=self.conv, user=u)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _unread(self, user):
        return ConversationMember.objects.get(
            conversation=self.conv,
            user=user,
        ).unread_count

    def _updated_at(self):
        return Conversation.objects.get(pk=self.conv.pk).updated_at

    def _created(self, user):
        """What *user*'s pages were told of each message posted."""
        return [
            data
            for event_type, data in told(user.pk)
            if event_type == "chat.message.created"
        ]

    def _notified(self):
        return set(
            Notification.objects.filter(origin="chat").values_list(
                "recipient_id", flat=True
            )
        )


@patch("workspace.notifications.tasks.send_push_notification.delay")
class PostMessageTests(MessagePostingMixin, TestCase):
    """workspace.chat.services.posting.post_message

    The helper every entry point goes through: it owns the row as well as
    the side effects, so a caller cannot create one without the other.
    """

    def test_creates_the_row_with_the_given_fields(self, _push):
        root = Message.objects.create(
            conversation=self.conv, author=self.alice, body="root"
        )

        with self.captureOnCommitCallbacks(execute=True):
            message = post_message(
                self.conv,
                self.author,
                "hello",
                body_html="<p>hello</p>",
                reply_to=root,
                thread_root=root,
            )

        message.refresh_from_db()
        self.assertEqual(message.conversation_id, self.conv.pk)
        self.assertEqual(message.author_id, self.author.id)
        self.assertEqual(message.body, "hello")
        self.assertEqual(message.body_html, "<p>hello</p>")
        self.assertEqual(message.reply_to_id, root.pk)
        self.assertEqual(message.thread_root_id, root.pk)
        self.assertEqual(message.kind, Message.Kind.USER)

    def test_delivers_without_an_enclosing_transaction(self, mock_push):
        before = self._updated_at()

        with self.captureOnCommitCallbacks(execute=True):
            message = post_message(self.conv, self.author, "hello")

        self.assertEqual(self._unread(self.alice), 1)
        self.assertEqual(self._unread(self.author), 0)
        self.assertGreater(self._updated_at(), before)
        (created,) = self._created(self.alice)
        self.assertEqual(
            created,
            {
                "uuid": str(message.uuid),
                "conversation": str(self.conv.uuid),
                "kind": "user",
                "author": user_summary(self.author),
                "thread_root": None,
            },
        )
        self.assertEqual(self._notified(), {self.alice.id, self.bob.id})
        self.assertEqual(mock_push.call_count, 2)

    def test_opting_out_shows_the_message_and_nothing_else(self, mock_push):
        before = self._updated_at()

        with self.captureOnCommitCallbacks(execute=True):
            message = post_message(
                self.conv,
                self.author,
                "Call started",
                deliver=False,
                kind=Message.Kind.SYSTEM,
            )

        self.assertEqual(message.kind, Message.Kind.SYSTEM)
        for user in (self.author, self.alice, self.bob, self.bot):
            self.assertEqual(self._unread(user), 0)
        self.assertEqual(self._updated_at(), before)
        # The pages open on the conversation still have to show it.
        for user in (self.author, self.alice, self.bob):
            self.assertEqual(
                [(name, data["uuid"]) for name, data in told(user.pk)],
                [("chat.message.created", str(message.uuid))],
            )
        self.assertEqual(told(self.bot.pk), [])
        self.assertEqual(self._notified(), set())
        mock_push.assert_not_called()


@patch("workspace.notifications.tasks.send_push_notification.delay")
class SendMessageEndpointTests(MessagePostingMixin, APITestCase):
    """POST /api/v1/chat/conversations/<uuid>/messages"""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.author)
        self.url = f"/api/v1/chat/conversations/{self.conv.uuid}/messages"

    def _send(self, body="hello"):
        # The bot member would otherwise answer eagerly (Celery runs inline in
        # tests), fail on the missing API key, and post an error message whose
        # own side effects would land in these assertions. views/messages.py
        # imports the trigger lazily, so the definition site is the one to
        # patch; views/interactions.py binds it at import time and needs its own.
        with self.captureOnCommitCallbacks(execute=True):
            with patch("workspace.chat.services.bot_replies.trigger_bot_response"):
                return self.client.post(self.url, {"body": body}, format="json")

    def test_increments_unread_for_others_and_not_the_author(self, _push):
        self._send()

        self.assertEqual(self._unread(self.alice), 1)
        self.assertEqual(self._unread(self.bob), 1)
        self.assertEqual(self._unread(self.author), 0)

    def test_bumps_the_conversation(self, _push):
        before = self._updated_at()
        self._send()
        self.assertGreater(self._updated_at(), before)

    def test_tells_every_human_member_the_author_included(self, _push):
        """The author's other pages show the message too. A bot reads no stream."""
        resp = self._send()

        for user in (self.alice, self.bob, self.author):
            (created,) = self._created(user)
            self.assertEqual(created["uuid"], resp.json()["uuid"])
            self.assertEqual(created["author"]["id"], self.author.id)
        self.assertEqual(told(self.bot.pk), [])

    def test_the_event_names_the_message_its_conversation_and_its_author(self, _push):
        resp = self._send()

        (event,) = envelopes(self.alice.pk)
        self.assertEqual(event["type"], "chat.message.created")
        self.assertEqual(event["subject"], resp.json()["uuid"])
        self.assertEqual(event["actor"]["id"], self.author.id)
        self.assertEqual(
            {key: event["data"][key] for key in ("uuid", "conversation")},
            {"uuid": resp.json()["uuid"], "conversation": str(self.conv.uuid)},
        )

    def test_notifies_the_other_human_members(self, mock_push):
        self._send()

        self.assertEqual(self._notified(), {self.alice.id, self.bob.id})
        self.assertEqual(mock_push.call_count, 2)


@patch("workspace.notifications.tasks.send_push_notification.delay")
class FanOutIsolationTests(MessagePostingMixin, APITestCase):
    """Neither half of the fan-out may take the other down with it.

    Django's commit loop drops every queued callback behind one that raises
    without robust=True, and the transaction has already committed by then.
    """

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.author)
        self.url = f"/api/v1/chat/conversations/{self.conv.uuid}/messages"

    def _send(self):
        with self.captureOnCommitCallbacks(execute=True):
            with patch("workspace.chat.services.bot_replies.trigger_bot_response"):
                return self.client.post(self.url, {"body": "hello"}, format="json")

    @patch(
        "workspace.core.events.push_event",
        side_effect=RuntimeError("redis down"),
    )
    def test_a_failing_sse_fan_out_still_notifies(self, mock_push_event, _push):
        # The test runner logs what the database wrapper would.
        with self.assertLogs("django.test", level="ERROR"):
            self._send()

        mock_push_event.assert_called()
        self.assertEqual(self._notified(), {self.alice.id, self.bob.id})

    @patch(
        "workspace.chat.services.posting.notify_new_message",
        side_effect=RuntimeError("broker down"),
    )
    def test_a_failing_notification_still_refreshes_clients(self, _notify, _push):
        with self.assertLogs("django.test", level="ERROR"):
            self._send()

        self.assertEqual(len(self._created(self.alice)), 1)


@patch("workspace.notifications.tasks.send_push_notification.delay")
class BotReplyTests(MessagePostingMixin, TestCase):
    """workspace.ai.services.responses.post_bot_message"""

    def setUp(self):
        super().setUp()
        self.ai_task = AITask.objects.create(
            owner=self.author,
            task_type=AITask.TaskType.CHAT,
        )

    def _reply(self, content="here you go"):
        with scripted(reply(content, input_tokens=1, output_tokens=1)):
            run = run_bot(
                self.bot.bot_profile,
                self.author,
                self.bot,
                self.conv.uuid,
                prompt("You are a bot.", "hello"),
            )
        with self.captureOnCommitCallbacks(execute=True):
            return post_bot_message(
                conversation=self.conv,
                bot_user=self.bot,
                run=run,
                ai_task=self.ai_task,
            )

    def test_increments_unread_for_everyone_but_the_bot(self, _push):
        self._reply()

        self.assertEqual(self._unread(self.author), 1)
        self.assertEqual(self._unread(self.alice), 1)
        self.assertEqual(self._unread(self.bot), 0)

    def test_bumps_the_conversation(self, _push):
        before = self._updated_at()
        self._reply()
        self.assertGreater(self._updated_at(), before)

    def test_tells_the_humans(self, _push):
        _body, message = self._reply()

        for user in (self.author, self.alice, self.bob):
            (created,) = self._created(user)
            self.assertEqual(created["uuid"], str(message.uuid))
            self.assertEqual(created["author"]["id"], self.bot.id)
        self.assertEqual(told(self.bot.pk), [])

    def test_notifies_the_humans(self, mock_push):
        self._reply()

        self.assertEqual(
            self._notified(),
            {self.author.id, self.alice.id, self.bob.id},
        )
        self.assertEqual(mock_push.call_count, 3)


@patch("workspace.notifications.tasks.send_push_notification.delay")
class InteractionAnswerTests(MessagePostingMixin, APITestCase):
    """POST /api/v1/chat/messages/<uuid>/answer

    Clicking a suggested option posts a real message into the conversation,
    so it owes the same five effects as any other message. It used to create
    the row and stop there.
    """

    def setUp(self):
        super().setUp()
        self.question = Message.objects.create(
            conversation=self.conv,
            author=self.bot,
            body="Which tone?",
        )
        MessageInteraction.objects.create(
            message=self.question,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Which tone?", "options": ["Formal", "Casual"]},
        )
        self.client = APIClient()
        self.client.force_authenticate(self.author)
        self.url = f"/api/v1/chat/messages/{self.question.uuid}/answer"

    def _answer(self):
        with self.captureOnCommitCallbacks(execute=True):
            with patch("workspace.chat.services.bot_replies.trigger_bot_response"):
                return self.client.post(self.url, {"option_index": 0}, format="json")

    def test_posts_the_answer_as_a_message(self, _push):
        resp = self._answer()
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(
            Message.objects.filter(
                conversation=self.conv,
                author=self.author,
                body="Formal",
            ).exists()
        )

    def test_increments_unread_for_the_other_members(self, _push):
        self._answer()

        self.assertEqual(self._unread(self.alice), 1)
        self.assertEqual(self._unread(self.bob), 1)
        self.assertEqual(self._unread(self.author), 0)

    def test_bumps_the_conversation(self, _push):
        before = self._updated_at()
        self._answer()
        self.assertGreater(self._updated_at(), before)

    def test_tells_every_human_member_whoever_answered_included(self, _push):
        resp = self._answer()

        for user in (self.alice, self.bob, self.author):
            (created,) = self._created(user)
            self.assertEqual(created["uuid"], resp.json()["uuid"])
            self.assertEqual(created["author"]["id"], self.author.id)
        self.assertEqual(told(self.bot.pk), [])

    def test_tells_the_question_was_answered(self, _push):
        resp = self._answer()

        interaction = MessageInteraction.objects.get(message=self.question)
        for user in (self.alice, self.bob, self.author):
            (answered,) = [
                data
                for event_type, data in told(user.pk)
                if event_type == "chat.interaction.updated"
            ]
            self.assertEqual(answered["uuid"], str(interaction.uuid))
            self.assertEqual(answered["message"], str(self.question.uuid))
            self.assertEqual(answered["conversation"], str(self.conv.uuid))
            self.assertEqual(
                answered["interaction"]["state"]["answer_message_id"],
                resp.json()["uuid"],
            )

    def test_notifies_the_other_human_members(self, mock_push):
        self._answer()

        self.assertEqual(self._notified(), {self.alice.id, self.bob.id})
        self.assertEqual(mock_push.call_count, 2)


@patch("workspace.notifications.tasks.send_push_notification.delay")
class CallSystemMessageTests(MessagePostingMixin, TestCase):
    """workspace.chat.services.calls.start_or_join_call

    Starting a call posts a system message, and that message deliberately
    skips most of the set: nobody's unread counter moves and nobody is
    notified. Its live delivery is the call's own event, told to every
    human member, the starter included.
    """

    def _start(self):
        from workspace.chat.services.calls import start_or_join_call

        with self.captureOnCommitCallbacks(execute=True):
            session, _, created = start_or_join_call(self.author, self.conv.uuid)
        self.assertTrue(created)
        return session

    def test_posts_a_system_message(self, _push):
        session = self._start()

        message = session.system_message
        self.assertEqual(message.kind, Message.Kind.SYSTEM)
        self.assertEqual(message.conversation_id, self.conv.pk)
        self.assertEqual(message.author_id, self.author.id)
        self.assertEqual(message.tool_data["session_id"], str(session.uuid))

    def test_moves_no_unread_counter(self, _push):
        self._start()

        for user in (self.author, self.alice, self.bob, self.bot):
            self.assertEqual(self._unread(user), 0)

    def test_notifies_nobody(self, mock_push):
        self._start()

        self.assertEqual(self._notified(), set())
        mock_push.assert_not_called()

    def test_announces_the_call_to_every_human_member(self, _push):
        from workspace.chat.tests.call_events import call_events

        self._start()

        for user in (self.author, self.alice, self.bob):
            events = [name for name, _data in call_events(user.id)]
            self.assertEqual(events, ["chat.call.started"], user.username)
        # A bot reads no stream.
        self.assertEqual(call_events(self.bot.id), [])

    def test_shows_its_message_to_every_human_member(self, _push):
        """The call event raises the banner; the message is what the flow and
        the conversation list show."""
        session = self._start()

        for user in (self.author, self.alice, self.bob):
            self.assertEqual(
                [message["uuid"] for message in self._created(user)],
                [str(session.system_message_id)],
                user.username,
            )
