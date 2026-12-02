from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.reading import mark_conversation_read
from workspace.chat.tests.stream import queue_position, told

User = get_user_model()


class MarkConversationReadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.user
        )
        self.membership = ConversationMember.objects.create(
            conversation=self.conv, user=self.user
        )
        mark_conversation_read(self.membership)

    def test_a_message_arrived_since_the_membership_was_read_is_read_too(self):
        """The view read the membership before a new message bumped its count:
        marking the conversation read still clears that message."""
        stale = ConversationMember.objects.get(pk=self.membership.pk)
        ConversationMember.objects.filter(pk=self.membership.pk).update(unread_count=1)

        mark_conversation_read(stale)

        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 0)


class ReadAnnouncementTests(TestCase):
    """A read is told when it catches the reader up, and only then."""

    def setUp(self):
        cache.clear()
        self.reader = User.objects.create_user(username="reader", password="x")
        self.author = User.objects.create_user(username="author", password="x")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        ConversationMember.objects.create(conversation=conv, user=self.author)
        self.membership = ConversationMember.objects.create(
            conversation=conv, user=self.reader, unread_count=2
        )
        self.read = ("chat.conversation.read", {"uuid": str(conv.pk)})

    def tearDown(self):
        cache.clear()

    def _read(self):
        with self.captureOnCommitCallbacks(execute=True):
            mark_conversation_read(self.membership)

    def test_catching_up_is_told_to_the_members(self):
        self._read()

        for user in (self.reader, self.author):
            self.assertEqual(told(user.pk), [self.read])

    def test_opening_a_conversation_already_read_tells_nobody(self):
        """No receipt moves: the author's page would read its list again for
        every member who looks at the conversation."""
        self._read()
        before = queue_position(self.author.pk)

        self._read()

        self.assertEqual(told(self.author.pk, before), [])
        self.assertEqual(told(self.reader.pk, before), [])
