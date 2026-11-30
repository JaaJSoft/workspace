import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.mail.models import (
    MailAccount,
    MailAttachment,
    MailFolder,
    MailMessage,
)

User = get_user_model()


class MailAttachmentSaveToFilesTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="u", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            imap_use_ssl=True,
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.message = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            subject="hi",
        )
        self.attachment = MailAttachment.objects.create(
            message=self.message,
            filename="doc.pdf",
            content_type="application/pdf",
            size=3,
            content=SimpleUploadedFile(
                "doc.pdf",
                b"pdf",
                content_type="application/pdf",
            ),
        )
        self.url = f"/api/v1/mail/attachments/{self.attachment.uuid}/save-to-files"

    def test_malformed_folder_returns_400(self):
        """Regression: a non-UUID folder reached File.objects.get(uuid=...),
        whose ValidationError slipped past `except File.DoesNotExist:` and
        surfaced as 500."""
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            data={"folder": "not-a-uuid"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder", resp.data)

    def test_save_into_a_folder(self):
        folder = File.objects.create(
            owner=self.user, name="Docs", node_type=File.NodeType.FOLDER
        )
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, {"folder": str(folder.uuid)}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(File.objects.get(uuid=resp.data["uuid"]).parent, folder)

    def test_folder_out_of_reach_answers_like_a_missing_one(self):
        other = User.objects.create_user(username="other", password="p")
        hidden = File.objects.create(
            owner=other, name="Theirs", node_type=File.NodeType.FOLDER
        )
        self.client.force_authenticate(self.user)
        missing = uuid.uuid4()
        answers = [
            self.client.post(self.url, {"folder": str(value)}, format="json")
            for value in (hidden.uuid, missing)
        ]
        self.assertEqual(answers[0].status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            answers[0].content.decode().replace(str(hidden.uuid), "X"),
            answers[1].content.decode().replace(str(missing), "X"),
        )
        self.assertFalse(File.objects.filter(parent=hidden).exists())

    def test_saving_twice_into_a_folder_keeps_both_files(self):
        """Regression: the second save hit the name the first one took and
        answered 500. Both copies are kept, the second under a free name."""
        folder = File.objects.create(
            owner=self.user, name="Docs", node_type=File.NodeType.FOLDER
        )
        self.client.force_authenticate(self.user)
        first = self.client.post(self.url, {"folder": str(folder.uuid)}, format="json")
        second = self.client.post(self.url, {"folder": str(folder.uuid)}, format="json")
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        names = set(
            File.objects.filter(parent=folder, deleted_at__isnull=True).values_list(
                "name", flat=True
            )
        )
        self.assertEqual(len(names), 2)
        self.assertIn("doc.pdf", names)

    def test_save_to_root_succeeds(self):
        """Sanity: omitting folder saves the attachment at the root."""
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["name"], "doc.pdf")
        self.assertIsNone(File.objects.get(uuid=resp.data["uuid"]).parent)

    def test_save_creates_independent_copy(self):
        """The saved file must be a real copy of the attachment blob, not a
        shared reference. The destination File's storage path must differ
        from the source attachment's path - otherwise deleting the mail
        message later would orphan the saved file. Pins the FieldFile-vs-
        File _committed pitfall.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        saved = File.objects.get(uuid=resp.data["uuid"])
        self.assertNotEqual(saved.content.name, self.attachment.content.name)
        with saved.content.open("rb") as f:
            self.assertEqual(f.read(), b"pdf")

    def test_missing_blob_returns_404(self):
        """Regression: if the underlying attachment blob has gone missing,
        attachment.content.open('rb') raises FileNotFoundError/OSError.
        Used to escape the existing `except MailAttachment.DoesNotExist:`
        and surface as 500. Must mirror the chat save-to-files 404.
        """
        self.client.force_authenticate(self.user)
        with patch.object(
            default_storage,
            "open",
            side_effect=FileNotFoundError("gone"),
        ):
            resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_source_open_failure_other_than_missing_is_not_404(self):
        """A storage error opening the attachment blob (permission denied, a
        remote flake) is not the attachment missing: it propagates to the
        5xx path instead of answering 404."""
        from rest_framework.test import APIRequestFactory, force_authenticate

        from workspace.mail.views.attachments import MailAttachmentSaveToFilesView

        request = APIRequestFactory().post(self.url, data={}, format="json")
        force_authenticate(request, user=self.user)
        with (
            patch.object(default_storage, "open", side_effect=PermissionError("no")),
            self.assertRaises(PermissionError),
        ):
            MailAttachmentSaveToFilesView.as_view()(request, uuid=self.attachment.uuid)

    def test_destination_save_failure_is_not_404(self):
        """Regression: a destination-side OSError (disk full on the dest
        path, perm denied, remote storage flake) used to be lumped under
        the source-blob 404 because the try/except wrapped both
        attachment.content.open() AND tree.create_file. The view
        must only translate FileNotFoundError from the source open into
        404; destination-side errors propagate (5xx via middleware).

        Calls the view's post() directly with a manually-built request
        rather than the test client: a destination OSError aborts the
        request transaction and causes a TransactionManagementError
        cascade through the test client's renderers. The direct call
        exercises the same view code with the same patched failure mode
        without that infrastructure noise.
        """
        from rest_framework.test import APIRequestFactory, force_authenticate

        from workspace.mail.views.attachments import MailAttachmentSaveToFilesView

        factory = APIRequestFactory()
        request = factory.post(self.url, data={}, format="json")
        force_authenticate(request, user=self.user)
        view = MailAttachmentSaveToFilesView.as_view()

        with patch.object(
            File._meta.get_field("content").storage,
            "_save",
            side_effect=OSError("disk full"),
        ):
            try:
                resp = view(request, uuid=self.attachment.uuid)
            except OSError:
                return  # OK: error propagated rather than mistranslated.
        self.assertNotEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
