"""The Conversations section Chat adds to a contact's page in People, and the
API filter that answers the same question."""

from datetime import timedelta

from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.person_section import person_conversations
from workspace.chat.tests.test_chat import ChatTestMixin
from workspace.people.services.persons import create_person

SECTION = 'data-section="chat"'


class PersonSectionSetup(ChatTestMixin):
    """The viewer is ``creator``, the contact is linked to ``member``: they
    share a direct message and a group."""

    def setUp(self):
        super().setUp()
        self.person = create_person(
            owner=self.creator, display_name="Mel", linked_user=self.member
        )
        self.client.force_login(self.creator)

    def _conversation(self, *users, title="", kind=Conversation.Kind.GROUP):
        conversation = Conversation.objects.create(
            kind=kind, title=title, created_by=users[0]
        )
        for user in users:
            ConversationMember.objects.create(conversation=conversation, user=user)
        return conversation

    def _leave(self, conversation, user):
        ConversationMember.objects.filter(conversation=conversation, user=user).update(
            left_at=timezone.now()
        )

    def _panel(self, person=None):
        person = person or self.person
        response = self.client.get(f"/people/{person.uuid}/panel")
        self.assertEqual(response.status_code, 200)
        return response


class PersonSectionTests(PersonSectionSetup, TestCase):
    def test_lists_the_direct_message_and_the_shared_groups(self):
        response = self._panel()

        self.assertContains(response, SECTION)
        for conversation in (self.dm, self.group):
            url = reverse("chat_ui:conversation", args=[conversation.pk])
            self.assertContains(response, f'href="{url}"', count=1)
        self.assertContains(response, "Test Group")

    def test_newest_activity_comes_first(self):
        now = timezone.now()
        for conversation, age in ((self.dm, 1), (self.group, 2)):
            Conversation.objects.filter(pk=conversation.pk).update(
                updated_at=now - timedelta(hours=age)
            )
        self.assertEqual(
            person_conversations(self.creator, self.person), [self.dm, self.group]
        )

        Conversation.objects.filter(pk=self.group.pk).update(updated_at=now)
        self.assertEqual(
            person_conversations(self.creator, self.person), [self.group, self.dm]
        )

    def test_a_conversation_the_viewer_is_not_in_is_never_listed(self):
        never_in = self._conversation(self.member, self.outsider, title="Secret plans")
        left = self._conversation(self.creator, self.member, title="Left behind")
        self._leave(left, self.creator)

        response = self._panel()

        self.assertNotContains(response, "Secret plans")
        self.assertNotContains(response, str(never_in.pk))
        self.assertNotContains(response, "Left behind")
        self.assertNotContains(response, str(left.pk))

    def test_a_group_the_contact_is_not_in_is_not_listed(self):
        self._conversation(self.creator, self.outsider, title="Without them")
        self._leave(self.group, self.member)

        self.assertEqual(person_conversations(self.creator, self.person), [self.dm])

    def test_the_direct_message_stays_when_the_contact_left_it(self):
        self._leave(self.dm, self.member)

        listed = person_conversations(self.creator, self.person)

        self.assertIn(self.dm, listed)
        [dm] = [c for c in listed if c == self.dm]
        self.assertEqual(dm.display_name, "member")

    def test_an_account_without_a_common_conversation_says_so(self):
        person = create_person(
            owner=self.creator, display_name="Ola", linked_user=self.outsider
        )
        response = self._panel(person)

        self.assertContains(response, SECTION)
        self.assertContains(response, "No conversations together yet.")

    def test_hidden_without_a_linked_account(self):
        person = create_person(owner=self.creator, display_name="Offline")
        self.assertNotContains(self._panel(person), SECTION)

    def test_hidden_on_the_viewers_own_contact(self):
        person = create_person(
            owner=self.creator, display_name="Me", linked_user=self.creator
        )
        self.assertNotContains(self._panel(person), SECTION)
        self.assertEqual(person_conversations(self.creator, person), [])

    def test_a_shared_contact_shows_each_viewer_their_own_conversations(self):
        team = Group.objects.create(name="Team")
        for user in (self.creator, self.extra_user):
            user.groups.add(team)
        shared = create_person(group=team, display_name="Mel", linked_user=self.member)
        theirs = self._conversation(self.extra_user, self.member, title="Side chat")

        self.assertEqual(
            set(person_conversations(self.creator, shared)), {self.dm, self.group}
        )
        self.assertEqual(person_conversations(self.extra_user, shared), [theirs])

    def test_more_conversations_cost_no_more_queries(self):
        self._panel()  # fills the per-user caches
        with CaptureQueriesContext(connection) as few:
            self._panel()
        for number in range(5):
            self._conversation(self.creator, self.member, title=f"Group {number}")
        with CaptureQueriesContext(connection) as many:
            self._panel()
        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


class MemberFilterTests(PersonSectionSetup, TestCase):
    def _get(self, **params):
        return self.client.get("/api/v1/chat/conversations", params)

    def _listed(self, **params):
        response = self._get(**params)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return {row["uuid"] for row in response.json()}

    def test_narrows_to_the_conversations_shared_with_someone(self):
        other = self._conversation(self.creator, self.outsider, title="Other")
        self._conversation(self.member, self.outsider, title="Secret plans")
        shared = {str(self.dm.pk), str(self.group.pk)}

        self.assertEqual(self._listed(member=self.member.pk), shared)
        self.assertEqual(self._listed(member_username="MEMBER"), shared)
        self.assertEqual(
            self._listed(member=f"{self.member.pk},{self.outsider.pk}"),
            {*shared, str(other.pk)},
        )
        self.assertEqual(self._listed(member="me"), {*shared, str(other.pk)})

    def test_an_account_met_nowhere_answers_like_one_that_does_not_exist(self):
        self._conversation(self.member, self.outsider, title="Secret plans")

        hidden = self._get(member=self.outsider.pk)
        unknown = self._get(member=999_999)

        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual(self._listed(member_username="nobody"), set())

    def test_a_value_that_is_no_id_is_refused(self):
        response = self._get(member="bob")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("member", response.json())
