"""A Last-Event-ID naming a message of another conversation tells nothing of it."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.posting import post_message
from workspace.chat.sse_provider import ChatSSEProvider
from workspace.chat.tests.stream import sent
from workspace.chat.tests.test_chat import ChatTestMixin

User = get_user_model()


class SSELastEventIDCrossConversationTests(ChatTestMixin, TestCase):
    """ChatSSEProvider must not trust a Last-Event-ID from a foreign conversation.

    A stream resumes from a place in its reader's own mailbox. A message UUID
    is no such place, whoever the message belongs to: the stream starts where
    a page that just loaded does, and replays nothing.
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

        provider = ChatSSEProvider(self.creator, last_event_id=str(foreign_msg.pk))

        self.assertFalse(provider.resumed)
        self.assertEqual(
            [name for name, _data in sent(provider.get_initial_events())],
            ["chat.unread.changed"],
        )
        self.assertEqual(provider.poll(None), [])
