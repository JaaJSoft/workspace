import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
    PinnedMessage,
    Reaction,
    ThreadParticipant,
)
from workspace.files.models import File

User = get_user_model()


class ForeignRowsAnswerLikeAbsentOnesTests(TestCase):
    """A message or attachment of a conversation the caller is not in gets the
    answer an unknown uuid gets, so no endpoint confirms that it exists."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="secret")
        self.mallory = User.objects.create_user(username="mallory", password="secret")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.alice
        )
        self.message = Message.objects.create(
            conversation=self.conversation, author=self.alice, body="private"
        )
        ThreadParticipant.objects.create(
            root_message=self.message, user=self.mallory, unread_count=2
        )
        self.attachment = MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile("doc.pdf", b"pdf", content_type="application/pdf"),
            original_name="doc.pdf",
            mime_type="application/pdf",
            size=3,
        )
        self.client.force_login(self.mallory)

    def tearDown(self):
        cache.clear()

    def _answers(self, method, url_name, foreign_uuid, **kwargs):
        """The answer about a foreign row and about an absent one: equal 404s."""
        call = getattr(self.client, method)
        path = kwargs.pop("path", {})
        foreign = call(
            reverse(url_name, kwargs={"uuid": foreign_uuid, **path}), **kwargs
        )
        absent = call(
            reverse(url_name, kwargs={"uuid": uuid.uuid4(), **path}), **kwargs
        )
        self.assertEqual(foreign.status_code, 404)
        return (foreign.status_code, foreign.content), (
            absent.status_code,
            absent.content,
        )

    def test_reading_a_message(self):
        for url_name in ("chat-message-detail", "chat-message-readers"):
            with self.subTest(url_name=url_name):
                foreign, absent = self._answers("get", url_name, self.message.uuid)
                self.assertEqual(foreign, absent)

    def test_editing_a_message(self):
        foreign, absent = self._answers(
            "patch",
            "chat-message-detail",
            self.message.uuid,
            data={"body": "rewritten"},
            content_type="application/json",
        )

        self.assertEqual(foreign, absent)
        self.message.refresh_from_db()
        self.assertEqual(self.message.body, "private")

    def test_deleting_a_message(self):
        foreign, absent = self._answers(
            "delete", "chat-message-detail", self.message.uuid
        )

        self.assertEqual(foreign, absent)
        self.message.refresh_from_db()
        self.assertIsNone(self.message.deleted_at)

    def test_reacting_to_a_message(self):
        foreign, absent = self._answers(
            "put", "chat-message-reaction", self.message.uuid, path={"emoji": "👍"}
        )

        self.assertEqual(foreign, absent)
        self.assertFalse(Reaction.objects.filter(message=self.message).exists())

    def test_taking_a_reaction_off_a_message(self):
        Reaction.objects.create(message=self.message, user=self.mallory, emoji="👍")

        foreign, absent = self._answers(
            "delete", "chat-message-reaction", self.message.uuid, path={"emoji": "👍"}
        )

        self.assertEqual(foreign, absent)
        self.assertTrue(Reaction.objects.filter(message=self.message).exists())

    def test_pinning_a_message(self):
        foreign, absent = self._answers("put", "chat-message-pin", self.message.uuid)

        self.assertEqual(foreign, absent)
        self.assertFalse(PinnedMessage.objects.filter(message=self.message).exists())

    def test_unpinning_a_message(self):
        PinnedMessage.objects.create(
            conversation=self.conversation, message=self.message, pinned_by=self.alice
        )

        foreign, absent = self._answers("delete", "chat-message-pin", self.message.uuid)

        self.assertEqual(foreign, absent)
        self.assertTrue(PinnedMessage.objects.filter(message=self.message).exists())

    def test_saving_an_attachment_to_files(self):
        foreign, absent = self._answers(
            "post", "chat-attachment-save-to-files", self.attachment.uuid
        )

        self.assertEqual(foreign, absent)
        self.assertFalse(File.objects.filter(owner=self.mallory).exists())

    def test_marking_a_thread_read(self):
        foreign, absent = self._answers("post", "chat-thread-read", self.message.uuid)

        self.assertEqual(foreign, absent)
        participant = ThreadParticipant.objects.get(
            root_message=self.message, user=self.mallory
        )
        self.assertEqual(participant.unread_count, 2)
