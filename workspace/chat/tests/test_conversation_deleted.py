"""A conversation that is deleted is said to those who were in it, whatever
deletes it."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.sse_provider import SLUG
from workspace.core.sse_registry import read_user_events

User = get_user_model()

DELETED = "chat.conversation.deleted"


class ConversationDeletedTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.gone = User.objects.create_user(username="carol", password="p")
        self.stranger = User.objects.create_user(username="eve", password="p")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conversation, user=user)
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.gone, left_at=timezone.now()
        )
        self.uuid = str(self.conversation.pk)
        self.deleted = (DELETED, {"uuid": self.uuid}, None)

    def told(self, user):
        """``[(type, data, actor)]`` *user* was told."""
        entries, _position = read_user_events(SLUG, getattr(user, "pk", user))
        return [
            (event["type"], event["data"], event["actor"])
            for _position, event in entries
        ]

    def announced(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_those_who_were_in_it_are_told(self):
        with self.announced():
            self.conversation.delete()

        self.assertEqual(self.told(self.alice), [self.deleted])
        self.assertEqual(self.told(self.bob), [self.deleted])
        # Who left it before, and who never was in it, hear nothing.
        self.assertEqual(self.told(self.gone), [])
        self.assertEqual(self.told(self.stranger), [])

    def test_one_going_with_its_last_group_is_said(self):
        team = Group.objects.create(name="Team")
        self.conversation.groups.add(team)
        with self.announced():
            team.delete()

        self.assertFalse(Conversation.objects.filter(pk=self.uuid).exists())
        self.assertIn(self.deleted, self.told(self.bob))

    def test_one_going_with_the_account_of_who_made_it_is_said(self):
        """To those who stay: the account going has nobody left to tell."""
        alice = self.alice.pk
        with self.announced():
            self.alice.delete()

        self.assertFalse(Conversation.objects.filter(pk=self.uuid).exists())
        self.assertEqual(self.told(self.bob), [self.deleted])
        self.assertEqual(self.told(alice), [])

    def test_so_is_one_going_with_accounts_deleted_several_at_once(self):
        """The admin deletes a selection of accounts as one queryset."""
        alice = self.alice.pk
        with self.announced():
            User.objects.filter(pk=alice).delete()

        self.assertEqual(self.told(self.bob), [self.deleted])
        self.assertEqual(self.told(alice), [])
