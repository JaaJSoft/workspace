"""Regression tests: a reply sent or saved from the app must carry the
In-Reply-To and References headers of the message it answers.

Without them the recipient's client opens a new conversation for every
reply, and our own thread reconstruction (services/threads.get_thread,
which walks In-Reply-To upward) sees the message coming back from the
Sent sync as an orphan.

The parent is identified by its MailMessage UUID and the Message-ID is
read from the DB: a client-supplied header value would let a caller graft
a reply onto any thread, including another account's.
"""

import uuid
from email import message_from_bytes
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.tests.imap_fake import fake_imap
from workspace.mail.tests.smtp_recorder import RecordingSMTP

User = get_user_model()


class ReplyThreadingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="threader", password="pass")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.account.set_password("secret")
        self.account.save()
        self.folder = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        self.parent = MailMessage.objects.create(
            account=self.account,
            folder=self.folder,
            imap_uid=1,
            message_id="<parent@example.com>",
            references="<root@example.com>",
            subject="Hello",
            date=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _send(self, **extra):
        payload = {
            "account": str(self.account.uuid),
            "to": ["bob@example.com"],
            "subject": "Re: Hello",
            "body_text": "sure",
            **extra,
        }
        server = RecordingSMTP()
        with (
            patch("workspace.mail.services.smtp.connect_smtp", return_value=server),
            patch("workspace.mail.services.imap_messages.append_to_sent"),
            patch("workspace.mail.services.imap_messages.mark_answered"),
        ):
            self.response = self.client.post(
                "/api/v1/mail/messages/send", payload, format="json"
            )
        self.assertEqual(server.transactions, 1)
        return server.message

    def test_sent_reply_carries_in_reply_to_and_references(self):
        msg = self._send(in_reply_to=str(self.parent.uuid))
        self.assertEqual(
            msg["In-Reply-To"],
            "<parent@example.com>",
            "a reply without In-Reply-To detaches from its thread everywhere",
        )
        self.assertEqual(msg["References"], "<root@example.com> <parent@example.com>")

    def test_sent_reply_threads_under_its_parent_in_our_own_view(self):
        """The Sent copy comes back through imap_parse; get_thread must then
        find the parent instead of treating the reply as a solo message."""
        from workspace.mail.services.imap_parse import _parse_message
        from workspace.mail.services.threads import get_thread

        raw = self._send(in_reply_to=str(self.parent.uuid)).as_string()
        sent_folder = MailFolder.objects.create(
            account=self.account, name="Sent", folder_type="sent"
        )
        reply = _parse_message(
            raw.encode("utf-8"), self.account, sent_folder, uid=2, flags=()
        )
        self.assertEqual(get_thread(reply), [self.parent, reply])

    def test_fresh_message_has_no_threading_headers(self):
        msg = self._send()
        self.assertIsNone(msg["In-Reply-To"])
        self.assertIsNone(msg["References"])

    def test_parent_from_another_account_is_ignored(self):
        other_user = User.objects.create_user(username="other", password="pass")
        other_account = MailAccount.objects.create(
            owner=other_user,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        other_folder = MailFolder.objects.create(
            account=other_account, name="INBOX", folder_type="inbox"
        )
        foreign = MailMessage.objects.create(
            account=other_account,
            folder=other_folder,
            imap_uid=1,
            message_id="<confidential@example.com>",
            date=timezone.now(),
        )

        msg = self._send(in_reply_to=str(foreign.uuid))
        self.assertEqual(self.response.status_code, 204)
        self.assertIsNone(msg["In-Reply-To"])
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_answered)

    def test_a_parent_that_does_not_exist_is_left_out_like_a_foreign_one(self):
        msg = self._send(in_reply_to=str(uuid.uuid4()))

        self.assertEqual(self.response.status_code, 204)
        self.assertIsNone(msg["In-Reply-To"])

    def test_the_answered_message_is_marked_answered(self):
        self._send(in_reply_to=str(self.parent.uuid))

        self.assertEqual(self.response.status_code, 204)
        self.assertEqual(self.response.content, b"")
        self.parent.refresh_from_db()
        self.assertTrue(self.parent.is_answered)
        answered = self.client.get(f"/api/v1/mail/messages/{self.parent.uuid}")
        self.assertIs(answered.data["is_answered"], True)

    def test_a_fresh_message_answers_nothing(self):
        self._send()

        self.assertEqual(self.response.status_code, 204)
        self.parent.refresh_from_db()
        self.assertFalse(self.parent.is_answered)

    def test_saved_draft_reply_carries_threading_headers(self):
        MailFolder.objects.create(
            account=self.account, name="Drafts", folder_type="drafts"
        )
        with fake_imap() as server, self.captureOnCommitCallbacks(execute=True):
            server.mailbox("Drafts")
            self.client.post(
                "/api/v1/mail/drafts",
                {
                    "account": str(self.account.uuid),
                    "to": ["bob@example.com"],
                    "subject": "Re: Hello",
                    "body_text": "later",
                    "in_reply_to": str(self.parent.uuid),
                },
                format="json",
            )

        (uid,) = server.uids("Drafts")
        msg = message_from_bytes(server.mailboxes["Drafts"].messages[uid].raw)
        self.assertEqual(msg["In-Reply-To"], "<parent@example.com>")
        self.assertEqual(msg["References"], "<root@example.com> <parent@example.com>")
