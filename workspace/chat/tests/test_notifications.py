from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services import pins
from workspace.core.sse_hub import get_hub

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

    def test_members_are_woken_once_the_write_commits(self):
        """A page woken before the commit reads the old rows; a write rolled
        back wakes nobody."""
        with patch.object(get_hub(), "publish") as publish:
            with self.captureOnCommitCallbacks() as callbacks:
                pins.pin_message(self.message, self.alice)
                publish.assert_not_called()
            for callback in callbacks:
                callback()

        ((slug, woken), options) = publish.call_args
        publish.assert_called_once()
        # Whoever did it is woken too: their other pages follow.
        self.assertEqual(
            (slug, set(woken), options),
            ("chat", {self.alice.id, self.bob.id}, {"dirty": True}),
        )
