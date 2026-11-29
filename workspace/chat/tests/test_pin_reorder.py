from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Conversation, ConversationMember, PinnedConversation

User = get_user_model()


class ConversationPinReorderTests(APITestCase):
    URL = "/api/v1/chat/conversations/reorder"

    def setUp(self):
        self.user = User.objects.create_user(username="u", password="p")
        self.conv1 = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="A",
            created_by=self.user,
        )
        self.conv2 = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="B",
            created_by=self.user,
        )
        for c in (self.conv1, self.conv2):
            ConversationMember.objects.create(conversation=c, user=self.user)
        self.pin1 = PinnedConversation.objects.create(
            owner=self.user,
            conversation=self.conv1,
            position=0,
        )
        self.pin2 = PinnedConversation.objects.create(
            owner=self.user,
            conversation=self.conv2,
            position=1,
        )

    def test_reorder_swaps_positions(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.URL,
            data={"uuids": [str(self.conv2.uuid), str(self.conv1.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.pin1.refresh_from_db()
        self.pin2.refresh_from_db()
        self.assertEqual(self.pin2.position, 0)
        self.assertEqual(self.pin1.position, 1)

    def test_reorder_with_unhashable_entry_returns_400(self):
        """Regression: a list/dict in the order array used to crash with
        TypeError ("unhashable type: 'dict'") at pin_map.get(uuid_str) and
        surface as 500. Must validate entries and return 4xx.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.URL,
            data={"uuids": [{"x": 1}, str(self.conv1.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["uuids"])

    def test_reorder_with_list_entry_returns_400(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.URL,
            data={"uuids": [["nested"], str(self.conv1.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["uuids"])

    def test_reorder_non_list_returns_400(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.URL,
            data={"uuids": "not-a-list"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["uuids"])

    def _positions(self):
        self.pin1.refresh_from_db()
        self.pin2.refresh_from_db()
        return self.pin1.position, self.pin2.position

    def test_a_list_leaving_a_pin_out_is_refused_and_moves_nothing(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.URL, data={"uuids": [str(self.conv2.uuid)]}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["uuids"])
        self.assertEqual(self._positions(), (0, 1))

    def test_a_conversation_that_is_not_pinned_answers_like_an_unknown_one(self):
        """Whether it is one of the caller's, someone else's or none at all."""
        import uuid

        stranger = User.objects.create_user(username="stranger", password="p")
        unpinned = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="C", created_by=self.user
        )
        ConversationMember.objects.create(conversation=unpinned, user=self.user)
        foreign = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="D", created_by=stranger
        )
        ConversationMember.objects.create(conversation=foreign, user=stranger)
        PinnedConversation.objects.create(
            owner=stranger, conversation=foreign, position=0
        )
        self.client.force_authenticate(self.user)

        def answer(extra):
            resp = self.client.post(
                self.URL,
                data={
                    "uuids": [str(self.conv2.uuid), str(self.conv1.uuid), str(extra)]
                },
                format="json",
            )
            return resp.status_code, resp.content.replace(str(extra).encode(), b"?")

        absent = answer(uuid.uuid4())
        self.assertEqual(absent[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(answer(unpinned.uuid), absent)
        self.assertEqual(answer(foreign.uuid), absent)
        self.assertEqual(self._positions(), (0, 1))
