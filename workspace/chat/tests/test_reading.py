from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.reading import mark_conversation_read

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
