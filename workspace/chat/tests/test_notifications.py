from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services import pins

User = get_user_model()


class MembersAreToldOnCommitTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conv, user=user)
        self.message = Message.objects.create(
            conversation=self.conv, author=self.bob, body="pin me"
        )

    @patch("workspace.core.sse_registry.notify_sse")
    def test_members_are_woken_once_the_write_commits(self, notify_sse):
        """A page woken before the commit reads the old rows; a write rolled
        back wakes nobody."""
        with self.captureOnCommitCallbacks() as callbacks:
            pins.pin_message(self.message, self.alice)
            notify_sse.assert_not_called()
        for callback in callbacks:
            callback()
        # Whoever did it is woken too: their other pages follow.
        self.assertCountEqual(
            [(call.args, call.kwargs) for call in notify_sse.call_args_list],
            [
                (("chat", self.alice.id), {"dirty": True}),
                (("chat", self.bob.id), {"dirty": True}),
            ],
        )
