"""The call of a conversation, as the chat answers for it."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone, translation

from workspace.ai.models import BotProfile
from workspace.calls.models import Call
from workspace.calls.services.calls import call_of
from workspace.calls.services.participants import enter, leave
from workspace.calls.sse_provider import SLUG as CALLS
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.call_source import ConversationCalls
from workspace.chat.services.conversations import get_unread_counts
from workspace.core.sse_registry import log_head, read_user_events
from workspace.notifications.models import Notification

from .stream import told

User = get_user_model()


class ConversationCallTestCase(TestCase):
    def setUp(self):
        self.alice, self.bob, self.carol = (
            User.objects.create_user(username=name, first_name=name.title())
            for name in ("alice", "bob", "carol")
        )
        self.group = self.conversation(self.alice, self.bob, title="Launch")
        self.source = ConversationCalls()

    def conversation(self, *members, kind=Conversation.Kind.GROUP, title=""):
        conversation = Conversation.objects.create(
            kind=kind, title=title, created_by=members[0]
        )
        for user in members:
            ConversationMember.objects.create(conversation=conversation, user=user)
        return conversation


class WhoMayCallTests(ConversationCallTestCase):
    def may_call(self, user, conversation):
        """Asked both ways, which have to agree."""
        reached = self.source.rows(user).filter(pk=conversation.pk).exists()
        self.assertEqual(user.pk in self.source.audience(conversation.pk), reached)
        return reached

    def test_the_people_of_the_conversation(self):
        self.assertTrue(self.may_call(self.alice, self.group))
        self.assertTrue(self.may_call(self.bob, self.group))
        self.assertFalse(self.may_call(self.carol, self.group))

    def test_not_someone_who_left(self):
        self.group.members.filter(user=self.bob).update(left_at=timezone.now())

        self.assertFalse(self.may_call(self.bob, self.group))

    def test_nobody_calls_a_bot(self):
        bot = User.objects.create_user(username="bot")
        BotProfile.objects.create(user=bot)
        dm = self.conversation(self.alice, bot, kind=Conversation.Kind.DM)

        self.assertEqual(call_of(self.alice, "conversation", dm.pk), (None, False))

        # The people a bot leaves behind may call each other.
        dm.members.filter(user=bot).update(left_at=timezone.now())
        self.assertTrue(self.may_call(self.alice, dm))


class NamingTests(ConversationCallTestCase):
    def test_a_call_goes_by_what_its_reader_calls_the_conversation(self):
        dm = self.conversation(self.alice, self.bob, kind=Conversation.Kind.DM)

        def names(user):
            names = self.source.names([self.group.pk, dm.pk], user)
            return names[self.group.pk], names[dm.pk]

        self.assertEqual(names(self.alice), ("Launch", "Bob"))
        self.assertEqual(names(self.bob), ("Launch", "Alice"))


class SystemLineTests(ConversationCallTestCase):
    def setUp(self):
        super().setUp()
        self.call, _created = call_of(self.alice, "conversation", self.group.pk)

    def committed(self, action, *args):
        with self.captureOnCommitCallbacks(execute=True):
            return action(*args)

    def line(self):
        return self.group.messages.get()

    @patch("workspace.notifications.tasks.send_push_notification.delay")
    def test_a_call_that_starts_writes_a_line(self, push):
        self.committed(enter, self.call, self.alice)

        line = self.line()
        self.assertEqual(line.kind, Message.Kind.SYSTEM)
        self.assertEqual(line.author, self.alice)
        self.assertEqual(
            line.tool_data,
            {"type": "call", "call": str(self.call.pk), "state": "active"},
        )
        # Shown to everyone, unread for nobody.
        for user in (self.alice, self.bob):
            ((event_type, data),) = told(user.pk)
            self.assertEqual(event_type, "chat.message.created")
            self.assertEqual(data["uuid"], str(line.pk))
            self.assertEqual(get_unread_counts(user)["total"], 0)
        self.assertFalse(Notification.objects.exists())
        push.assert_not_called()

    def test_the_line_says_how_long_the_call_was(self):
        with patch("django.utils.timezone.now", return_value=timezone.now()) as now:
            mine = self.committed(enter, self.call, self.alice)
            self.committed(enter, self.call, self.bob)
            before = log_head(self.bob.pk)
            now.return_value += timedelta(minutes=5, seconds=3)
            self.committed(leave, mine)
            self.assertEqual(self.line().tool_data["state"], "active")
            self.committed(leave, self.call.participants.get())

        line = self.line()
        self.assertEqual(line.tool_data["state"], "ended")
        self.assertEqual(line.tool_data["duration_seconds"], 303)
        self.assertEqual(line.body, "Call ended - 5 min")
        ((event_type, data),) = told(self.bob.pk, after=before)
        self.assertEqual(event_type, "chat.message.updated")
        self.assertEqual(data["uuid"], str(line.pk))
        self.assertIsNotNone(data["edited_at"])

    def test_each_call_has_its_own_line(self):
        for _ in range(2):
            self.committed(leave, self.committed(enter, self.call, self.alice))
        self.committed(enter, self.call, self.alice)

        self.assertEqual(
            [line.tool_data["state"] for line in self.group.messages.order_by("uuid")],
            ["ended", "ended", "active"],
        )

    def test_the_line_is_kept_in_the_source_language(self):
        """Once for every member: each reads it in their own from its facts."""
        with translation.override("fr"):
            mine = self.committed(enter, self.call, self.alice)
            self.assertEqual(self.line().body, "Call started")
            self.committed(leave, mine)

        self.assertEqual(self.line().body, "Call ended - 0s")

    def test_a_call_whose_line_was_cleared_leaves_the_one_before_alone(self):
        self.committed(leave, self.committed(enter, self.call, self.alice))
        before = self.line().tool_data
        mine = self.committed(enter, self.call, self.alice)
        self.group.messages.filter(tool_data__state="active").delete()

        with patch("django.utils.timezone.now", return_value=timezone.now()) as now:
            now.return_value += timedelta(minutes=5)
            self.committed(leave, mine)

        self.call.refresh_from_db()
        self.assertIsNone(self.call.live_since)
        self.assertEqual(self.line().tool_data, before)


class DeletedConversationTests(ConversationCallTestCase):
    def test_its_call_ends_and_goes_with_it(self):
        call, _created = call_of(self.alice, "conversation", self.group.pk)
        with self.captureOnCommitCallbacks(execute=True):
            enter(call, self.alice)
        before = log_head(self.bob.pk)

        with self.captureOnCommitCallbacks(execute=True):
            self.group.delete()

        ((_position, ended),), _end = read_user_events(CALLS, self.bob.pk, before)
        self.assertEqual(ended["type"], "calls.call.ended")
        self.assertEqual(ended["data"]["uuid"], str(call.pk))
        self.assertFalse(Call.objects.exists())
