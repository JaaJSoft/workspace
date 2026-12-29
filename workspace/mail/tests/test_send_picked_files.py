"""Attaching workspace files to an outgoing email via ``files``.

Safety net for the resolve-and-authorize block: accessible files are
streamed into the SMTP message, anything unknown or inaccessible rejects
the send as a whole.
"""

import uuid
from smtplib import SMTPServerDisconnected
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.services import tree
from workspace.mail.models import MailAccount, MailFolder
from workspace.mail.tests.smtp_recorder import RecordingSMTP

User = get_user_model()


@patch("workspace.mail.services.imap_sync.sync_folder_messages")
@patch("workspace.mail.services.imap_messages.append_to_sent")
@patch("workspace.mail.services.smtp.connect_smtp")
class SendPickedFilesTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="sender", password="p")
        self.other = User.objects.create_user(username="other", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="sender@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="sender@example.com",
        )
        self.account.set_password("secret")
        self.account.save()
        self.client.force_authenticate(self.user)

    def _send(self, files):
        return self.client.post(
            "/api/v1/mail/messages/send",
            {
                "account": str(self.account.uuid),
                "to": ["bob@example.com"],
                "subject": "With attachment",
                "body_text": "hi",
                "files": [str(u) for u in files],
            },
            format="json",
        )

    def test_owned_file_is_attached_to_the_outgoing_message(
        self, mock_connect, _append, _sync
    ):
        server = RecordingSMTP()
        mock_connect.return_value = server
        src = tree.create_file(
            self.user,
            "report.txt",
            content=SimpleUploadedFile(
                "report.txt", b"quarterly numbers", content_type="text/plain"
            ),
        )
        resp = self._send([src.uuid])
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(server.transactions, 1)
        outgoing = server.message
        parts = [p for p in outgoing.walk() if p.get_filename() == "report.txt"]
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].get_payload(decode=True), b"quarterly numbers")
        self.assertEqual(parts[0].get_content_type(), src.mime_type)
        self.assertEqual(parts[0].get_content_type(), "text/plain")

    def test_foreign_file_rejects_the_send(self, mock_connect, _append, _sync):
        server = RecordingSMTP()
        mock_connect.return_value = server
        src = tree.create_file(
            self.other,
            "secret.txt",
            content=SimpleUploadedFile("secret.txt", b"x", content_type="text/plain"),
        )
        hidden = self._send([src.uuid])
        unknown = self._send([uuid.uuid4()])
        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("files", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual(server.transactions, 0)

    def test_unknown_uuid_rejects_the_send(self, mock_connect, _append, _sync):
        server = RecordingSMTP()
        mock_connect.return_value = server
        resp = self._send([uuid.uuid4()])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(server.transactions, 0)

    def test_uploads_ride_in_a_repeated_field_named_file(
        self, mock_connect, _append, _sync
    ):
        server = RecordingSMTP()
        mock_connect.return_value = server
        resp = self.client.post(
            "/api/v1/mail/messages/send",
            {
                "account": str(self.account.uuid),
                "to": ["bob@example.com"],
                "subject": "Two uploads",
                "body_text": "hi",
                "file": [
                    SimpleUploadedFile("one.txt", b"first", content_type="text/plain"),
                    SimpleUploadedFile("two.txt", b"second", content_type="text/plain"),
                ],
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT, resp.content)
        sent = {
            part.get_filename(): part.get_payload(decode=True)
            for part in server.message.walk()
            if part.get_filename()
        }
        self.assertEqual(sent, {"one.txt": b"first", "two.txt": b"second"})

    def test_another_users_account_answers_like_an_unknown_one(
        self, mock_connect, _append, _sync
    ):
        server = RecordingSMTP()
        mock_connect.return_value = server
        foreign = MailAccount.objects.create(
            owner=self.other,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        absent = uuid.uuid4()

        def send(account):
            return self.client.post(
                "/api/v1/mail/messages/send",
                {"account": str(account), "to": ["bob@example.com"]},
                format="json",
            )

        hidden = send(foreign.uuid)
        unknown = send(absent)

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.assertEqual(server.transactions, 0)

    def test_a_send_names_at_least_one_recipient(self, mock_connect, _append, _sync):
        server = RecordingSMTP()
        mock_connect.return_value = server
        for to in ([], None):
            body = {"account": str(self.account.uuid), "subject": "Nobody"}
            if to is not None:
                body["to"] = to
            resp = self.client.post("/api/v1/mail/messages/send", body, format="json")
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn("to", resp.data)
        self.assertEqual(server.transactions, 0)

    def test_a_server_refusing_the_message_answers_502(
        self, mock_connect, _append, _sync
    ):
        mock_connect.side_effect = OSError("connection refused")

        resp = self._send([])

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to send email"})

    def test_a_server_that_never_confirms_says_the_outcome_is_unknown(
        self, mock_connect, append, _sync
    ):
        server = RecordingSMTP()
        server.getreply = MagicMock(side_effect=SMTPServerDisconnected("gone"))
        mock_connect.return_value = server

        resp = self._send([])

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertIn("may have been sent", resp.data["detail"])
        append.assert_not_called()

    def test_a_server_gone_before_the_quit_reply_answers_sent(
        self, mock_connect, append, _sync
    ):
        MailFolder.objects.create(
            account=self.account, name="Sent", display_name="Sent", folder_type="sent"
        )
        server = RecordingSMTP()
        server.quit = MagicMock(side_effect=SMTPServerDisconnected("gone"))
        server.close = MagicMock()
        mock_connect.return_value = server

        resp = self._send([])

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        append.assert_called_once()

    @override_settings(MAIL_MAX_ATTACHMENTS_SIZE=20 * 1024 * 1024)
    def test_attachments_over_the_limit_are_refused_up_front(
        self, mock_connect, _append, _sync
    ):
        server = RecordingSMTP()
        mock_connect.return_value = server
        picked = tree.create_file(
            self.user,
            "big.bin",
            content=SimpleUploadedFile("big.bin", b"x" * (12 * 1024 * 1024)),
        )
        resp = self.client.post(
            "/api/v1/mail/messages/send",
            {
                "account": str(self.account.uuid),
                "to": ["bob@example.com"],
                "subject": "Too big",
                "body_text": "hi",
                "files": [str(picked.uuid)],
                # Each half fits on its own; the limit is on their total.
                "file": [SimpleUploadedFile("upload.bin", b"y" * (9 * 1024 * 1024))],
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            resp.data["detail"], "Attachments are limited to 20 MB per email."
        )
        self.assertEqual(server.transactions, 0)

    @override_settings(MAIL_MAX_ATTACHMENTS_SIZE=len(b"quarterly numbers"))
    def test_attachments_exactly_at_the_limit_are_sent(
        self, mock_connect, _append, _sync
    ):
        server = RecordingSMTP()
        mock_connect.return_value = server
        src = tree.create_file(
            self.user,
            "report.txt",
            content=SimpleUploadedFile("report.txt", b"quarterly numbers"),
        )
        resp = self._send([src.uuid])
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(server.transactions, 1)
