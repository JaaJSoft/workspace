"""An attachment through the API: what it is at its path, its bytes at
``/content`` (in place) and ``/download`` (as a file).

Also pins that a vanished blob (storage cleanup, migration, manual deletion)
returns 404 instead of letting FileNotFoundError propagate as a 500. Mirrors
the behavior of MailAttachmentSaveToFilesView (test_attachment_save_to_files).
"""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail.models import (
    MailAccount,
    MailAttachment,
    MailFolder,
    MailMessage,
)

User = get_user_model()


class MailAttachmentTestCase(APITestCase):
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
        self.url = f"/api/v1/mail/attachments/{self.attachment.uuid}"


class MailAttachmentDetailTests(MailAttachmentTestCase):
    def test_the_path_answers_what_the_attachment_is(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.json(),
            {
                "uuid": str(self.attachment.uuid),
                "filename": "doc.pdf",
                "content_type": "application/pdf",
                "size": 3,
                "content_id": "",
                "is_inline": False,
                "content_url": f"{self.url}/content",
                "download_url": f"{self.url}/download",
            },
        )

    def test_unauthenticated_rejected(self):
        for suffix in ("", "/content", "/download"):
            resp = self.client.get(f"{self.url}{suffix}")
            self.assertIn(resp.status_code, (401, 403), suffix)

    def test_another_users_attachment_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="p")
        self.client.force_authenticate(stranger)

        for suffix in ("", "/content", "/download"):
            hidden = self.client.get(f"{self.url}{suffix}")
            unknown = self.client.get(
                f"/api/v1/mail/attachments/{uuid.uuid4()}{suffix}"
            )
            self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND, suffix)
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (unknown.status_code, unknown.content),
                suffix,
            )


class MailAttachmentBytesTests(MailAttachmentTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_content_serves_the_bytes_in_place(self):
        resp = self.client.get(f"{self.url}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Accept-Ranges"], "bytes")
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp["Content-Disposition"].startswith("inline"))
        self.assertIn("doc.pdf", resp["Content-Disposition"])
        self.assertEqual(b"".join(resp.streaming_content), b"pdf")

    def test_download_serves_the_bytes_as_a_file(self):
        resp = self.client.get(f"{self.url}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Accept-Ranges"], "bytes")
        self.assertTrue(resp["Content-Disposition"].startswith("attachment"))
        self.assertIn("doc.pdf", resp["Content-Disposition"])
        self.assertEqual(b"".join(resp.streaming_content), b"pdf")

    def test_range_request_supports_resume(self):
        """Download managers issue Range to resume an interrupted save."""
        for suffix in ("/content", "/download"):
            resp = self.client.get(f"{self.url}{suffix}", HTTP_RANGE="bytes=1-")
            self.assertEqual(resp.status_code, status.HTTP_206_PARTIAL_CONTENT)
            self.assertEqual(resp["Content-Range"], "bytes 1-2/3")
            body = b"".join(resp.streaming_content)
            self.assertEqual(body, b"df")

    def test_missing_blob_returns_404(self):
        """If the underlying blob has gone missing, attachment.content.open('rb')
        raises FileNotFoundError. Without the catch, this surfaces as 500.
        Must return 404 to mirror MailAttachmentSaveToFilesView."""
        for suffix in ("/content", "/download"):
            with patch.object(
                default_storage,
                "open",
                side_effect=FileNotFoundError("gone"),
            ):
                resp = self.client.get(f"{self.url}{suffix}")
            self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
