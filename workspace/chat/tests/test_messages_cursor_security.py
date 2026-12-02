"""A Last-Event-ID naming a message of another conversation tells nothing of it."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.posting import post_message
from workspace.chat.tests.test_chat import ChatTestMixin
from workspace.core.event_log import START

User = get_user_model()


class SSELastEventIDCrossConversationTests(ChatTestMixin, TestCase):
    """The stream must not trust a Last-Event-ID from a foreign conversation.

    A stream resumes from a place in its reader's own log. A message UUID is
    no such place, whoever the message belongs to: the stream starts where a
    page that just loaded does, and replays nothing.
    """

    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_foreign_last_event_id_falls_back_to_the_head(self):
        # Foreign conversation creator is NOT a member of, with one message
        # whose created_at is far in the past so the assertion is unambiguous.
        foreign_conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="Outsiders Only",
            created_by=self.outsider,
        )
        ConversationMember.objects.create(
            conversation=foreign_conv,
            user=self.outsider,
        )
        foreign_msg = Message.objects.create(
            conversation=foreign_conv,
            author=self.outsider,
            body="foreign-secret",
        )
        Message.objects.filter(pk=foreign_msg.pk).update(
            created_at="2020-01-01T00:00:00Z",
        )

        # Queued long after the foreign message was written.
        with (
            patch("workspace.notifications.tasks.send_push_notification.delay"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            post_message(self.group, self.member, "already on the page")

        self.client.force_login(self.creator)

        def messages_told(last_event_id):
            answer = self.client.get(
                "/api/v1/stream/snapshot", {"last_event_id": last_event_id}
            )
            return [
                event["data"]["message"]["body"]
                for event in answer.json()["events"]
                if event["type"] == "chat.message.created"
            ]

        self.assertEqual(messages_told(str(foreign_msg.pk)), [])
        # Where a real place in the log has what was queued replayed.
        self.assertEqual(messages_told(START), ["already on the page"])
