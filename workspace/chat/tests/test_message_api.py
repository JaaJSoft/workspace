"""The message as the API answers it: sent, read, edited, deleted, listed."""

import uuid
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Conversation, ConversationMember, Message

from .test_chat import ChatTestMixin

MESSAGE_KEYS = [
    "attachments",
    "author",
    "body",
    "body_html",
    "conversation",
    "created_at",
    "deleted_at",
    "edited_at",
    "interaction",
    "kind",
    "last_reply_at",
    "link_previews",
    "pinned_at",
    "pinned_by",
    "reactions",
    "reply_count",
    "reply_to",
    "thread_root",
    "tool_data",
    "uuid",
]


@patch("workspace.notifications.tasks.send_push_notification.delay")
class MessageApiTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client.force_authenticate(self.member)

    def tearDown(self):
        cache.clear()

    def messages_url(self, conversation=None):
        conversation = conversation or self.group
        return f"/api/v1/chat/conversations/{conversation.uuid}/messages"

    def url(self, message_uuid):
        return f"/api/v1/chat/messages/{message_uuid}"

    def _send(self, body="hello", **fields):
        return self.client.post(
            self.messages_url(), {"body": body, **fields}, format="json"
        )

    # -- sending

    def test_sending_answers_the_message_as_a_read_shows_it(self, _push):
        resp = self._send()
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        sent = resp.json()
        self.assertEqual(sorted(sent), MESSAGE_KEYS)
        self.assertEqual(sent, self.client.get(self.url(sent["uuid"])).json())
        [listed] = self.client.get(self.messages_url()).json()
        self.assertEqual(sent, listed)
        self.assertEqual(
            sent["conversation"],
            {"uuid": str(self.group.uuid), "kind": "group", "title": "Test Group"},
        )
        self.assertEqual(
            sent["author"],
            {
                "id": self.member.id,
                "username": "member",
                "first_name": "",
                "last_name": "",
                "avatar_url": sent["author"]["avatar_url"],
            },
        )
        self.assertTrue(sent["created_at"].endswith("Z"))
        self.assertEqual(
            (sent["reply_to"], sent["thread_root"], sent["pinned_at"]),
            (None, None, None),
        )

    def test_a_reply_names_the_message_answered(self, _push):
        root = Message.objects.create(
            conversation=self.group, author=self.creator, body="root"
        )
        resp = self._send("answer", reply_to=str(root.uuid))
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["reply_to"]["uuid"], str(root.uuid))
        self.assertEqual(resp.data["reply_to"]["author"]["id"], self.creator.id)
        self.assertEqual(str(resp.data["thread_root"]), str(root.uuid))

    def test_a_reply_to_a_message_of_another_conversation_answers_like_an_unknown_one(
        self, _push
    ):
        elsewhere = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Elsewhere", created_by=self.creator
        )
        ConversationMember.objects.create(conversation=elsewhere, user=self.creator)
        hidden = Message.objects.create(
            conversation=elsewhere, author=self.creator, body="private"
        )
        own_dm = Message.objects.create(
            conversation=self.dm, author=self.creator, body="in our dm"
        )

        def answer(message_uuid):
            resp = self._send("answer", reply_to=str(message_uuid))
            return resp.status_code, resp.content.replace(
                str(message_uuid).encode(), b"?"
            )

        absent = answer(uuid.uuid4())
        self.assertEqual(absent[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(answer(hidden.uuid), absent)
        self.assertEqual(answer(own_dm.uuid), absent)
        self.assertEqual(
            list(self._send("answer", reply_to=str(hidden.uuid)).data), ["reply_to"]
        )
        self.assertFalse(Message.objects.filter(body="answer").exists())

    def test_a_message_with_neither_text_nor_file_is_refused_under_body(self, _push):
        resp = self._send("   ")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["body"])

    def test_more_files_than_a_message_takes_are_refused_under_files(self, _push):
        uploads = [
            SimpleUploadedFile(f"note{i}.txt", b"hello", content_type="text/plain")
            for i in range(11)
        ]
        resp = self.client.post(
            self.messages_url(), {"body": "", "file": uploads}, format="multipart"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["files"])
        self.assertFalse(Message.objects.filter(conversation=self.group).exists())

    def test_uploads_come_back_as_attachments_naming_where_their_bytes_are(self, _push):
        uploads = [
            SimpleUploadedFile("a.txt", b"first", content_type="text/plain"),
            SimpleUploadedFile("b.txt", b"second", content_type="text/plain"),
        ]
        resp = self.client.post(
            self.messages_url(), {"body": "", "file": uploads}, format="multipart"
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        attachments = resp.json()["attachments"]
        self.assertEqual(
            sorted(a["original_name"] for a in attachments), ["a.txt", "b.txt"]
        )
        for attachment in attachments:
            base = f"/api/v1/chat/attachments/{attachment['uuid']}"
            self.assertEqual(attachment["content_url"], f"{base}/content")
            self.assertEqual(attachment["download_url"], f"{base}/download")
            self.assertEqual(attachment["message"], resp.json()["uuid"])
            self.assertEqual(attachment["author"]["id"], self.member.id)
            self.assertNotIn("url", attachment)

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(
        self, _push
    ):
        self.client.force_authenticate(self.outsider)
        for method, body in (("get", None), ("post", {"body": "hello"})):
            with self.subTest(method=method):

                def answer(conversation_uuid, method=method, body=body):
                    resp = getattr(self.client, method)(
                        f"/api/v1/chat/conversations/{conversation_uuid}/messages",
                        body,
                        format="json",
                    )
                    return resp.status_code, resp.content

                self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
                self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
        self.assertFalse(Message.objects.filter(conversation=self.group).exists())

    # -- editing

    def test_the_author_edits_and_gets_the_message_back(self, _push):
        sent = self._send().json()
        resp = self.client.patch(self.url(sent["uuid"]), {"body": "bye"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        edited = resp.json()
        self.assertEqual(sorted(edited), MESSAGE_KEYS)
        self.assertEqual(edited["body"], "bye")
        self.assertTrue(edited["edited_at"].endswith("Z"))
        self.assertEqual(edited, self.client.get(self.url(sent["uuid"])).json())

    def test_another_member_may_not_edit(self, _push):
        sent = self._send().json()
        self.client.force_authenticate(self.creator)
        resp = self.client.patch(self.url(sent["uuid"]), {"body": "bye"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertEqual(Message.objects.get(pk=sent["uuid"]).body, "hello")

    def test_an_edit_to_nothing_is_refused_under_body(self, _push):
        sent = self._send().json()
        for body in ({"body": "  "}, {}):
            with self.subTest(body=body):
                resp = self.client.patch(self.url(sent["uuid"]), body, format="json")
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(list(resp.data), ["body"])
        self.assertEqual(Message.objects.get(pk=sent["uuid"]).body, "hello")

    # -- deleting

    def test_another_member_may_not_delete(self, _push):
        sent = self._send().json()
        self.client.force_authenticate(self.creator)
        resp = self.client.delete(self.url(sent["uuid"]))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIsNone(Message.objects.get(pk=sent["uuid"]).deleted_at)

    def test_a_deleted_message_stays_listed_emptied(self, _push):
        sent = self._send().json()
        resp = self.client.delete(self.url(sent["uuid"]))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")

        [listed] = self.client.get(self.messages_url()).json()
        self.assertEqual(listed["uuid"], sent["uuid"])
        self.assertEqual((listed["body"], listed["body_html"]), ("", ""))
        self.assertTrue(listed["deleted_at"].endswith("Z"))
        self.assertEqual(listed, self.client.get(self.url(sent["uuid"])).json())

    def test_a_deleted_message_is_gone_for_an_edit_or_a_second_delete(self, _push):
        sent = self._send().json()
        self.client.delete(self.url(sent["uuid"]))
        absent = self.client.delete(self.url(uuid.uuid4()))
        again = self.client.delete(self.url(sent["uuid"]))
        self.assertEqual(
            (again.status_code, again.content), (absent.status_code, absent.content)
        )
        self.assertEqual(again.status_code, status.HTTP_404_NOT_FOUND)
        edit = self.client.patch(self.url(sent["uuid"]), {"body": "bye"}, format="json")
        self.assertEqual(edit.status_code, status.HTTP_404_NOT_FOUND)

    # -- listing

    def test_the_list_is_newest_first_unless_asked_otherwise(self, _push):
        first = self._send("first").json()["uuid"]
        second = self._send("second").json()["uuid"]

        def uuids(**params):
            return [
                m["uuid"] for m in self.client.get(self.messages_url(), params).json()
            ]

        self.assertEqual(uuids(), [second, first])
        self.assertEqual(uuids(ordering="-created_at"), [second, first])
        self.assertEqual(uuids(ordering="created_at"), [first, second])

    # -- typing

    def test_typing_answers_nothing(self, _push):
        url = f"/api/v1/chat/conversations/{self.group.uuid}/typing"
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")

    def test_typing_in_a_conversation_out_of_reach_answers_like_an_unknown_one(
        self, _push
    ):
        self.client.force_authenticate(self.outsider)

        def answer(conversation_uuid):
            resp = self.client.post(
                f"/api/v1/chat/conversations/{conversation_uuid}/typing"
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.group.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.group.uuid)[0], status.HTTP_404_NOT_FOUND)
