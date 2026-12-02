import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)
from workspace.files.models import File
from workspace.users.services.settings import set_setting

User = get_user_model()


class AttachmentSaveToFilesTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="u", password="p")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            title="G",
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        self.message = Message.objects.create(
            conversation=self.conv,
            author=self.user,
            body="hi",
        )
        self.attachment = MessageAttachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile(
                "doc.pdf",
                b"pdf",
                content_type="application/pdf",
            ),
            original_name="doc.pdf",
            mime_type="application/pdf",
            size=3,
        )
        self.url = f"/api/v1/chat/attachments/{self.attachment.uuid}/save-to-files"

    def test_malformed_folder_returns_400(self):
        """Regression: the folder was passed straight to File.objects.get(uuid=...)
        without validation. A non-UUID string raised ValueError from the UUIDField
        cleaning layer, slipped past `except File.DoesNotExist:`, and surfaced as
        500. Must validate and return 4xx.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            data={"folder": "not-a-uuid"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["folder"])
        self.assertFalse(File.objects.filter(owner=self.user).exists())

    def test_save_to_root_succeeds(self):
        """Sanity: omitting the folder, or naming none, saves the attachment
        at the root. The answer is the file, as the files API shows it."""
        self.client.force_authenticate(self.user)
        for body in ({}, {"folder": None}):
            with self.subTest(body=body):
                resp = self.client.post(self.url, data=body, format="json")
                self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
                saved = File.objects.get(uuid=resp.data["uuid"])
                self.assertIsNone(saved.parent_id)
                self.assertEqual(resp.data["name"], saved.name)
                self.assertNotIn("file_uuid", resp.data)
                self.assertNotIn("detail", resp.data)

    def test_saving_twice_keeps_both_files(self):
        """A second save met the name of the first and answered 500."""
        self.client.force_authenticate(self.user)
        first = self.client.post(self.url, data={}, format="json")
        second = self.client.post(self.url, data={}, format="json")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertNotEqual(first.data["uuid"], second.data["uuid"])
        names = set(File.objects.filter(owner=self.user).values_list("name", flat=True))
        self.assertEqual(len(names), 2)
        self.assertIn("doc.pdf", names)

    def test_save_creates_independent_copy(self):
        """The saved file must be a real copy of the attachment blob, not a
        shared reference. Specifically, the destination File's storage path
        must differ from the source attachment's path - otherwise deleting
        the conversation later would orphan the saved file. This pins down
        the FieldFile-vs-File _committed pitfall: if we ever pass the source
        FieldFile straight through to FileField, Django would skip
        storage.save() and the two rows would point at the same blob.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        saved = File.objects.get(uuid=resp.data["uuid"])
        self.assertNotEqual(saved.content.name, self.attachment.file.name)
        with saved.content.open("rb") as f:
            self.assertEqual(f.read(), b"pdf")

    def test_missing_blob_returns_404(self):
        """Regression: if the underlying attachment blob has gone missing,
        attachment.file.open('rb') raises FileNotFoundError/OSError. This
        used to escape the existing `except MessageAttachment.DoesNotExist:`
        and surface as 500. Must mirror the download view's 404 handling.
        """
        self.client.force_authenticate(self.user)
        with patch.object(
            default_storage,
            "open",
            side_effect=FileNotFoundError("gone"),
        ):
            resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)


class SaveToFilesMissingAttachmentTests(APITestCase):
    """What the toast shows when the attachment is gone: its own words, not
    the bare "Not found." of any route."""

    def setUp(self):
        self.user = User.objects.create_user(username="u", password="p")
        self.outsider = User.objects.create_user(username="o", password="p")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="G", created_by=self.user
        )
        ConversationMember.objects.create(conversation=conv, user=self.user)
        message = Message.objects.create(conversation=conv, author=self.user, body="hi")
        self.attachment = MessageAttachment.objects.create(
            message=message,
            file=SimpleUploadedFile("doc.pdf", b"pdf", content_type="application/pdf"),
            original_name="doc.pdf",
            mime_type="application/pdf",
            size=3,
        )

    def tearDown(self):
        cache.clear()

    def _save(self, attachment_uuid):
        url = f"/api/v1/chat/attachments/{attachment_uuid}/save-to-files"
        return self.client.post(url, data={}, format="json")

    def _save_without_blob(self):
        with patch.object(
            default_storage, "open", side_effect=FileNotFoundError("gone")
        ):
            return self._save(self.attachment.uuid)

    def test_a_missing_blob_says_the_attachment_is_not_found(self):
        self.client.force_authenticate(self.user)
        resp = self._save_without_blob()
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(resp.json(), {"detail": "Attachment not found."})

    def test_a_missing_blob_is_worded_in_the_reader_s_language(self):
        set_setting(self.user, "core", "language", "fr")
        self.client.force_login(self.user)
        resp = self._save_without_blob()
        self.assertEqual(resp.json(), {"detail": "Pièce jointe introuvable."})

    def test_an_attachment_out_of_reach_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.outsider)
        hidden = self._save(self.attachment.uuid)
        unknown = self._save(uuid.uuid4())
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (unknown.status_code, unknown.content),
        )
        self.assertEqual(unknown.json(), {"detail": "Attachment not found."})


class SaveToFilesTargetFolderTests(APITestCase):
    """The target folder is one the user may create files in, nothing else."""

    def setUp(self):
        from django.contrib.auth.models import Group

        from workspace.files.services import tree

        self.user = User.objects.create_user(username="u", password="p")
        self.other = User.objects.create_user(username="o", password="p")
        self.team = Group.objects.create(name="Team")
        self.user.groups.add(self.team)
        self.other.groups.add(self.team)
        self.group_root = tree.create_folder(self.other, "Team", group=self.team)
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="G", created_by=self.user
        )
        ConversationMember.objects.create(conversation=conv, user=self.user)
        attachment = MessageAttachment.objects.create(
            message=Message.objects.create(
                conversation=conv, author=self.user, body="hi"
            ),
            file=SimpleUploadedFile("doc.pdf", b"pdf"),
            original_name="doc.pdf",
            mime_type="application/pdf",
            size=3,
        )
        self.url = f"/api/v1/chat/attachments/{attachment.uuid}/save-to-files"
        self.client.force_authenticate(self.user)

    def _save(self, folder_uuid):
        return self.client.post(self.url, {"folder": str(folder_uuid)}, "json")

    def _answer(self, folder_uuid):
        resp = self._save(folder_uuid)
        return resp.status_code, resp.content.replace(str(folder_uuid).encode(), b"?")

    def test_a_folder_of_a_group_the_user_left_answers_like_a_missing_one(self):
        from uuid import uuid4

        from workspace.files.services import tree

        own_folder = tree.create_folder(self.user, "Mine", parent=self.group_root)
        self.user.groups.remove(self.team)

        left = self._answer(own_folder.uuid)

        self.assertEqual(left, self._answer(uuid4()))
        self.assertEqual(left[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(self._save(own_folder.uuid).data), ["folder"])
        self.assertFalse(File.objects.filter(parent=own_folder).exists())

    def test_a_folder_of_the_user_group_is_a_valid_target(self):
        response = self._save(self.group_root.uuid)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        saved = File.objects.get(uuid=response.data["uuid"])
        self.assertEqual(saved.parent_id, self.group_root.pk)
        self.assertEqual(saved.group_id, self.team.pk)

    def test_a_folder_shared_read_write_is_not_a_target(self):
        from workspace.files.models import FileShare
        from workspace.files.services import tree

        theirs = tree.create_folder(self.other, "Theirs")
        FileShare.objects.create(
            file=theirs,
            shared_by=self.other,
            shared_with=self.user,
            permission=FileShare.Permission.READ_WRITE,
        )

        from uuid import uuid4

        refused = self._answer(theirs.uuid)

        self.assertEqual(refused, self._answer(uuid4()))
        self.assertEqual(refused[0], status.HTTP_400_BAD_REQUEST)
        self.assertFalse(File.objects.filter(parent=theirs).exists())
