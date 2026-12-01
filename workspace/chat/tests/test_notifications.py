from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.notifications import notify_conversation_members

User = get_user_model()


class NotifyConversationMembersTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conv, user=user)

    @patch("workspace.chat.services.notifications.notify_sse")
    def test_members_are_woken_once_the_write_commits(self, notify_sse):
        """A stream woken before the commit polls the old rows and misses the
        change until its next wake-up; a write rolled back wakes nobody."""
        with self.captureOnCommitCallbacks() as callbacks:
            notify_conversation_members(self.conv, exclude_user=self.alice)
            notify_sse.assert_not_called()
        for callback in callbacks:
            callback()
        notify_sse.assert_called_once_with("chat", self.bob.id, dirty=True)
