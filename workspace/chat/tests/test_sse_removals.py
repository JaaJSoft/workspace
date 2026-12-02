"""Removals that delete their row still reach the members' streams.

A removed reaction and an unpinned message leave no row behind to describe:
the event is told from what the service was handed.
"""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    PinnedMessage,
    Reaction,
)
from workspace.chat.sse_provider import ChatSSEProvider
from workspace.users.serializers import UserSummarySerializer

from .stream import sent

User = get_user_model()


class RemovalEventsTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.carol = User.objects.create_user(username="carol", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.alice)
        ConversationMember.objects.create(conversation=self.conv, user=self.bob)
        self.message = Message.objects.create(
            conversation=self.conv, author=self.bob, body="Hello"
        )
        self.client = APIClient()
        self.client.force_authenticate(self.alice)
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _events(self, provider, name):
        return [data for event, data in sent(provider.poll("dirty")) if event == name]

    def _remove_reaction(self):
        Reaction.objects.create(message=self.message, user=self.alice, emoji="👍")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(
                reverse(
                    "chat-message-reaction",
                    kwargs={"uuid": self.message.uuid, "emoji": "👍"},
                )
            )
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Reaction.objects.filter(message=self.message).exists())

    def _unpin(self):
        PinnedMessage.objects.create(
            conversation=self.conv, message=self.message, pinned_by=self.alice
        )
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(
                f"/api/v1/chat/messages/{self.message.uuid}/pin"
            )
        self.assertEqual(response.status_code, 204)

    def test_another_member_receives_a_removed_reaction(self):
        stream = ChatSSEProvider(self.bob, last_event_id=None)

        self._remove_reaction()

        self.assertEqual(
            self._events(stream, "chat.reaction.removed"),
            [
                {
                    "message": str(self.message.uuid),
                    "conversation": str(self.conv.uuid),
                    "emoji": "👍",
                    "user": dict(UserSummarySerializer(self.alice).data),
                }
            ],
        )

    def test_another_member_receives_an_unpin(self):
        stream = ChatSSEProvider(self.bob, last_event_id=None)

        self._unpin()

        self.assertEqual(
            self._events(stream, "chat.message.unpinned"),
            [
                {
                    "uuid": str(self.message.uuid),
                    "conversation": str(self.conv.uuid),
                    "unpinned_by": dict(UserSummarySerializer(self.alice).data),
                }
            ],
        )

    def test_a_removal_is_delivered_once(self):
        stream = ChatSSEProvider(self.bob, last_event_id=None)
        self._unpin()

        self._events(stream, "chat.message.unpinned")

        self.assertEqual(self._events(stream, "chat.message.unpinned"), [])

    def test_every_stream_of_the_member_receives_it(self):
        first = ChatSSEProvider(self.bob, last_event_id=None)
        second = ChatSSEProvider(self.bob, last_event_id=None)

        self._remove_reaction()

        self.assertEqual(len(self._events(first, "chat.reaction.removed")), 1)
        self.assertEqual(len(self._events(second, "chat.reaction.removed")), 1)

    def test_whoever_removed_it_is_told_and_outsiders_are_not(self):
        """Their other pages drop the reaction and the pin as well."""
        own = ChatSSEProvider(self.alice, last_event_id=None)
        outsider = ChatSSEProvider(self.carol, last_event_id=None)

        self._remove_reaction()
        self._unpin()

        removals = {"chat.reaction.removed", "chat.message.unpinned"}

        def removed(stream):
            return [
                name for name, _data in sent(stream.poll("dirty")) if name in removals
            ]

        self.assertEqual(
            removed(own), ["chat.reaction.removed", "chat.message.unpinned"]
        )
        self.assertEqual(removed(outsider), [])

    def test_a_member_who_left_receives_nothing(self):
        stream = ChatSSEProvider(self.bob, last_event_id=None)
        ConversationMember.objects.filter(conversation=self.conv, user=self.bob).update(
            left_at=self.message.created_at
        )

        self._unpin()

        self.assertEqual(self._events(stream, "chat.message.unpinned"), [])

    def test_a_stream_opened_after_the_removal_does_not_replay_it(self):
        # The page it belongs to was rendered from the database after the row
        # was gone.
        self._unpin()

        stream = ChatSSEProvider(self.bob, last_event_id=None)

        self.assertEqual(self._events(stream, "chat.message.unpinned"), [])
