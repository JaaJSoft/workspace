import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.files.services import tree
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
        """Regression: the folder was passed straight to File.objects.get(uuid=...)
        without validation. A non-UUID string raised ValidationError from the
        UUIDField cleaning layer, slipped past `except File.DoesNotExist:`, and
        surfaced as 500. Must validate and return 4xx.
        """
        self.client.force_authenticate(self.user)
        resp = self.client.post(
            self.url,
            data={"folder": "not-a-uuid"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder", resp.data)
        self.assertFalse(File.objects.exists())

    def test_save_to_root_answers_the_file(self):
        """Omitting the folder saves the attachment at the root."""
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, data={}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        saved = File.objects.get()
        self.assertEqual(resp.data["uuid"], str(saved.uuid))
        self.assertEqual(resp.data["name"], "doc.pdf")
        self.assertEqual(resp.data["mime_type"], "application/pdf")
        self.assertIsNone(saved.parent_id)
        self.assertEqual(saved.owner, self.user)

    def test_a_name_that_is_a_path_is_saved_under_its_last_part(self):
        self.client.force_authenticate(self.user)
        for filename, name in (("../x.pdf", "x.pdf"), ("report/", "upload")):
            with self.subTest(filename):
                MailAttachment.objects.filter(pk=self.attachment.pk).update(
                    filename=filename
                )
                resp = self.client.post(self.url, data={}, format="json")
                self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
                self.assertEqual(resp.data["name"], name)

    def test_a_null_folder_is_the_root(self):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url, data={"folder": None}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(File.objects.get().parent_id)

    def test_save_into_a_folder(self):
        folder = tree.create_folder(self.user, "Invoices")
        self.client.force_authenticate(self.user)

        resp = self.client.post(
            self.url, data={"folder": str(folder.uuid)}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        saved = File.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(saved.parent_id, folder.pk)

    def test_saving_twice_keeps_both_files(self):
        self.client.force_authenticate(self.user)

        first = self.client.post(self.url, data={}, format="json")
        second = self.client.post(self.url, data={}, format="json")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertNotEqual(first.data["uuid"], second.data["uuid"])
        self.assertNotEqual(first.data["name"], second.data["name"])
        files = list(File.objects.filter(owner=self.user))
        self.assertEqual(len(files), 2)
        self.assertNotEqual(files[0].content.name, files[1].content.name)
        for saved in files:
            with saved.content.open("rb") as f:
                self.assertEqual(f.read(), b"pdf")

    def test_a_folder_out_of_reach_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="p")
        foreign = tree.create_folder(stranger, "Private")
        absent = uuid.uuid4()
        self.client.force_authenticate(self.user)

        hidden = self.client.post(
            self.url, data={"folder": str(foreign.uuid)}, format="json"
        )
        unknown = self.client.post(
            self.url, data={"folder": str(absent)}, format="json"
        )

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.assertFalse(File.objects.filter(owner=self.user).exists())

    def test_another_users_attachment_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="p")
        self.client.force_authenticate(stranger)

        hidden = self.client.post(self.url, data={}, format="json")
        unknown = self.client.post(
            f"/api/v1/mail/attachments/{uuid.uuid4()}/save-to-files",
            data={},
            format="json",
        )

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertFalse(File.objects.exists())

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
        # What the page shows: DRF's generic "Not found." says nothing of it.
        self.assertEqual(resp.json(), {"detail": "Attachment not found."})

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
