"""workspace.chat.services.sending: where the bytes of a message's files go."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import TestCase

from workspace.chat.models import Conversation, ConversationMember, MessageAttachment
from workspace.chat.services.sending import MessageRefused, send_message
from workspace.common.storage.facade import BlobStorage
from workspace.files.services import tree

User = get_user_model()


def _upload(name="note.txt", content=b"hello"):
    return SimpleUploadedFile(name, content, content_type="text/plain")


class AttachmentStorageTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username="author", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="G", created_by=self.author
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.author)
        self.saves = []
        save = BlobStorage.save

        def recording_save(storage, name, content, max_length=None):
            stored = save(storage, name, content, max_length=max_length)
            if stored.replace("\\", "/").startswith("chat/"):
                self.saves.append((stored, len(connection.atomic_blocks)))
            return stored

        patcher = mock.patch.object(BlobStorage, "save", recording_save)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _stored(self):
        return [name for name, _depth in self.saves]

    def test_blobs_are_stored_outside_any_transaction(self):
        outside = len(connection.atomic_blocks)
        picked = tree.create_file(self.author, "doc.txt", content=_upload("doc.txt"))

        message = send_message(
            self.conv, self.author, "", uploads=[_upload()], picked_files=[picked]
        )

        self.assertEqual(MessageAttachment.objects.filter(message=message).count(), 2)
        self.assertEqual([depth for _name, depth in self.saves], [outside, outside])

    def test_a_row_that_never_lands_takes_every_blob_with_it(self):
        save = MessageAttachment.save
        calls = []

        def second_insert_fails(attachment, *args, **kwargs):
            calls.append(attachment)
            if len(calls) == 2:
                raise DatabaseError("disk I/O error")
            return save(attachment, *args, **kwargs)

        with (
            mock.patch.object(MessageAttachment, "save", second_insert_fails),
            self.assertRaises(DatabaseError),
        ):
            send_message(
                self.conv, self.author, "", uploads=[_upload("a.txt"), _upload("b.txt")]
            )

        self.assertTrue(self._stored())
        for name in self._stored():
            self.assertFalse(default_storage.exists(name), name)
        self.assertFalse(MessageAttachment.objects.exists())

    def test_a_picked_file_without_its_bytes_takes_the_uploads_blobs_with_it(self):
        picked = tree.create_file(self.author, "gone.txt", content=_upload("gone.txt"))
        picked.content.storage.delete(picked.content.name)

        with self.assertRaises(MessageRefused):
            send_message(
                self.conv, self.author, "", uploads=[_upload()], picked_files=[picked]
            )

        self.assertEqual(len(self._stored()), 1)
        self.assertFalse(default_storage.exists(self._stored()[0]))
        self.assertFalse(MessageAttachment.objects.exists())
