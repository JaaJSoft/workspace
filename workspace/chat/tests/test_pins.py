"""Pinning through the API: a conversation for oneself, a message for everyone
in its conversation."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Message, PinnedConversation, PinnedMessage
from workspace.users.serializers import UserSummarySerializer

from .stream import told
from .test_chat import ChatTestMixin

User = get_user_model()


class ConversationPinTests(ChatTestMixin, APITestCase):
    """PUT and DELETE /api/v1/chat/conversations/<uuid>/pin"""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.member)

    def url(self, conversation_uuid):
        return f"/api/v1/chat/conversations/{conversation_uuid}/pin"

    def _pinned(self, user):
        return list(
            PinnedConversation.objects.filter(owner=user)
            .order_by("position")
            .values_list("conversation_id", flat=True)
        )

    def test_put_pins_and_answers_nothing(self):
        resp = self.client.put(self.url(self.group.uuid))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self._pinned(self.member), [self.group.uuid])

    def test_pinning_twice_keeps_one_pin(self):
        self.client.put(self.url(self.group.uuid))
        resp = self.client.put(self.url(self.group.uuid))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self._pinned(self.member), [self.group.uuid])

    def test_a_new_pin_goes_after_the_others(self):
        self.client.put(self.url(self.group.uuid))
        self.client.put(self.url(self.dm.uuid))
        self.assertEqual(self._pinned(self.member), [self.group.uuid, self.dm.uuid])

    def test_a_pin_is_one_s_own(self):
        self.client.put(self.url(self.group.uuid))
        self.assertEqual(self._pinned(self.creator), [])

    def test_delete_unpins_and_repeating_it_changes_nothing(self):
        self.client.put(self.url(self.group.uuid))
        for _ in range(2):
            resp = self.client.delete(self.url(self.group.uuid))
            self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
            self.assertEqual(resp.content, b"")
        self.assertEqual(self._pinned(self.member), [])

    def test_the_conversation_says_whether_the_caller_pinned_it(self):
        self.client.put(self.url(self.group.uuid))
        listed = {
            c["uuid"]: (c["is_pinned"], c["pin_position"])
            for c in self.client.get("/api/v1/chat/conversations").json()
        }
        position = PinnedConversation.objects.get(owner=self.member).position
        self.assertEqual(
            listed,
            {str(self.group.uuid): (True, position), str(self.dm.uuid): (False, None)},
        )

    def test_the_list_narrows_to_the_pinned_ones_or_to_the_others(self):
        self.client.put(self.url(self.group.uuid))

        def uuids(pinned):
            listed = self.client.get("/api/v1/chat/conversations", {"pinned": pinned})
            return [c["uuid"] for c in listed.json()]

        self.assertEqual(uuids("true"), [str(self.group.uuid)])
        self.assertEqual(uuids("false"), [str(self.dm.uuid)])

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)
        for method in ("put", "delete"):
            with self.subTest(method=method):

                def answer(conversation_uuid, method=method):
                    resp = getattr(self.client, method)(self.url(conversation_uuid))
                    return resp.status_code, resp.content

                self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
                self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.assertEqual(self._pinned(self.outsider), [])


class MessagePinTests(ChatTestMixin, APITestCase):
    """PUT and DELETE /api/v1/chat/messages/<uuid>/pin"""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.message = Message.objects.create(
            conversation=self.group, author=self.creator, body="pin me"
        )
        self.other = Message.objects.create(
            conversation=self.group, author=self.creator, body="not me"
        )
        self.client.force_authenticate(self.member)

    def tearDown(self):
        cache.clear()

    def url(self, message_uuid):
        return f"/api/v1/chat/messages/{message_uuid}/pin"

    def _pins(self):
        return PinnedMessage.objects.filter(message=self.message)

    def test_pinning_again_tells_nobody(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.put(self.url(self.message.uuid))
            self.client.put(self.url(self.message.uuid))
        pinned = (
            "chat.message.pinned",
            {
                "uuid": str(self.message.uuid),
                "conversation": str(self.group.uuid),
                "pinned_by": dict(UserSummarySerializer(self.member).data),
            },
        )
        # Once, and to whoever pinned it too: their other pages follow.
        for user in (self.creator, self.member):
            self.assertEqual(told(user.pk), [pinned])

    def test_unpinning_what_is_not_pinned_tells_nobody(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(self.url(self.message.uuid))
        self.assertEqual(told(self.creator.pk), [])

    def test_the_pinned_messages_can_be_listed_the_last_pinned_first(self):
        # Pinned in the order opposite to the one they were sent in.
        self.client.put(self.url(self.other.uuid))
        self.client.put(self.url(self.message.uuid))
        PinnedMessage.objects.filter(message=self.other).update(
            created_at=timezone.now() - timezone.timedelta(hours=1)
        )
        resp = self.client.get(
            f"/api/v1/chat/conversations/{self.group.uuid}/messages",
            {"pinned": "true", "ordering": "-pinned_at"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row["uuid"] for row in resp.data],
            [str(self.message.uuid), str(self.other.uuid)],
        )

    def test_put_pins_for_the_conversation_and_answers_nothing(self):
        resp = self.client.put(self.url(self.message.uuid))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        pin = self._pins().get()
        self.assertEqual(pin.conversation_id, self.group.uuid)
        self.assertEqual(pin.pinned_by, self.member)

    def test_pinning_twice_keeps_the_first_pin(self):
        self.client.put(self.url(self.message.uuid))
        self.client.force_authenticate(self.creator)
        resp = self.client.put(self.url(self.message.uuid))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self._pins().get().pinned_by, self.member)

    def test_a_message_carries_its_pin(self):
        detail = f"/api/v1/chat/messages/{self.message.uuid}"
        before = self.client.get(detail).json()
        self.assertEqual((before["pinned_at"], before["pinned_by"]), (None, None))

        self.client.put(self.url(self.message.uuid))

        after = self.client.get(detail).json()
        self.assertTrue(after["pinned_at"].endswith("Z"))
        self.assertEqual(
            after["pinned_by"],
            {
                "id": self.member.id,
                "username": "member",
                "first_name": "",
                "last_name": "",
                "avatar_url": after["pinned_by"]["avatar_url"],
            },
        )

    def test_the_list_narrows_to_the_pinned_messages_or_to_the_others(self):
        self.client.put(self.url(self.message.uuid))
        messages = f"/api/v1/chat/conversations/{self.group.uuid}/messages"

        def uuids(pinned):
            listed = self.client.get(messages, {"pinned": pinned})
            return [m["uuid"] for m in listed.json()]

        self.assertEqual(uuids("true"), [str(self.message.uuid)])
        self.assertEqual(uuids("false"), [str(self.other.uuid)])

    def test_any_member_unpins_and_repeating_it_changes_nothing(self):
        self.client.put(self.url(self.message.uuid))
        self.client.force_authenticate(self.creator)
        for _ in range(2):
            resp = self.client.delete(self.url(self.message.uuid))
            self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
            self.assertEqual(resp.content, b"")
        self.assertFalse(self._pins().exists())

    def test_a_deleted_message_cannot_be_pinned(self):
        Message.objects.filter(pk=self.message.pk).update(deleted_at=timezone.now())
        resp = self.client.put(self.url(self.message.uuid))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(self._pins().exists())

    def test_a_message_deleted_while_the_request_ran_is_not_pinned(self):
        from workspace.chat.services.deletion import soft_delete_message
        from workspace.chat.views.messages import MessagePinView

        get_object = MessagePinView.get_object

        def deleted_meanwhile(view):
            loaded = get_object(view)
            soft_delete_message(Message.objects.get(pk=loaded.pk))
            return loaded

        with patch.object(MessagePinView, "get_object", deleted_meanwhile):
            resp = self.client.put(self.url(self.message.uuid))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(self._pins().exists())
