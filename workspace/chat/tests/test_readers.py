import uuid

from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.chat.models import ConversationMember, Message

from .test_chat import ChatTestMixin


class MessageReadersTests(ChatTestMixin, APITestCase):
    """Tests for GET /api/v1/chat/messages/<uuid>/readers"""

    def _url(self, msg_uuid):
        return f"/api/v1/chat/messages/{msg_uuid}/readers"

    def _message(self):
        return Message.objects.create(
            conversation=self.group,
            author=self.creator,
            body="Hello",
        )

    def test_nobody_has_read_at_first(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self._url(self._message().uuid))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [(r["user"]["username"], r["read_at"]) for r in resp.data],
            [("member", None)],
        )

    def test_readers_after_mark_read(self):
        msg = self._message()
        membership = ConversationMember.objects.get(
            conversation=self.group,
            user=self.member,
        )
        membership.last_read_at = timezone.now()
        membership.save(update_fields=["last_read_at"])

        self.client.force_authenticate(self.creator)
        resp = self.client.get(self._url(msg.uuid))
        self.assertEqual(resp.status_code, 200)
        [reader] = resp.json()
        self.assertEqual(
            reader["user"],
            {
                "id": self.member.id,
                "username": "member",
                "first_name": "",
                "last_name": "",
                "avatar_url": reader["user"]["avatar_url"],
            },
        )
        self.assertTrue(reader["read_at"].endswith("Z"))

    def test_someone_who_read_before_the_message_has_not_read_it(self):
        ConversationMember.objects.filter(
            conversation=self.group, user=self.member
        ).update(last_read_at=timezone.now())
        msg = self._message()

        self.client.force_authenticate(self.creator)
        resp = self.client.get(self._url(msg.uuid))
        self.assertEqual([r["read_at"] for r in resp.data], [None])

    def test_author_excluded_from_readers(self):
        self.client.force_authenticate(self.creator)
        resp = self.client.get(self._url(self._message().uuid))
        self.assertNotIn(self.creator.id, [r["user"]["id"] for r in resp.data])

    def test_a_message_out_of_reach_answers_like_an_unknown_one(self):
        msg = self._message()
        self.client.force_authenticate(self.outsider)

        def answer(msg_uuid):
            resp = self.client.get(self._url(msg_uuid))
            return resp.status_code, resp.content

        self.assertEqual(answer(msg.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(msg.uuid)[0], 404)

    def test_a_deleted_message_has_no_readers_to_list(self):
        msg = self._message()
        Message.objects.filter(pk=msg.pk).update(deleted_at=timezone.now())
        self.client.force_authenticate(self.creator)
        self.assertEqual(self.client.get(self._url(msg.uuid)).status_code, 404)
