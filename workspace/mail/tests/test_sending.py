"""The shared delivery service.

It is what the compose dialog's endpoint and the assistant's tools both call,
so the invariants that used to live inside a view are pinned here once.
"""

import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from workspace.mail import tasks as mail_tasks
from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.services.sending import deliver_email
from workspace.mail.services.smtp import SentMessage
from workspace.mail.tests.imap_fake import fake_imap

User = get_user_model()

BCC_HEADER = b"Bcc: hidden@example.com\r\n"
OUTGOING = b"Message-ID: <hi@example.com>\r\nSubject: Hi\r\n\r\nhello\r\n"


def sent_message():
    """A SentMessage as send_email leaves it: the Sent copy in a temp file."""
    file = tempfile.TemporaryFile()
    file.write(BCC_HEADER + OUTGOING)
    return SentMessage(file, "<hi@example.com>", outgoing_start=len(BCC_HEADER))


class DeliverEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="sender", password="pw")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="me@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="me@example.com",
        )
        self.sent = MailFolder.objects.create(
            account=self.account,
            name="Sent",
            display_name="Sent",
            folder_type="sent",
        )
        self.delivery = sent_message()

    def test_the_archived_variant_is_what_reaches_the_sent_folder(self):
        appended = []
        with (
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch(
                "workspace.mail.services.imap_messages.append_to_sent",
                side_effect=lambda account, file, msg_id: appended.append(
                    (file.read(), msg_id)
                ),
            ),
            patch.object(mail_tasks.sync_folder, "delay") as queue_sync,
        ):
            result = deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        self.assertTrue(result.archived)
        self.assertEqual(appended, [(BCC_HEADER + OUTGOING, "<hi@example.com>")])
        queue_sync.assert_called_once_with(str(self.sent.uuid))
        self.assertTrue(self.delivery.file.closed)

    def test_the_sent_folder_is_resynced_outside_the_request(self):
        with (
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch("workspace.mail.services.imap_messages.append_to_sent"),
            patch.object(mail_tasks.sync_folder, "delay"),
            patch("workspace.mail.services.imap_sync.sync_folder_messages") as sync,
        ):
            deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        sync.assert_not_called()

    def test_a_broker_failure_does_not_undo_the_archived_copy(self):
        with (
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch("workspace.mail.services.imap_messages.append_to_sent"),
            patch.object(
                mail_tasks.sync_folder,
                "delay",
                side_effect=ConnectionError("broker down"),
            ),
        ):
            result = deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        self.assertTrue(result.archived)

    def test_a_failed_archive_is_reported_but_the_send_still_stands(self):
        with (
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch(
                "workspace.mail.services.imap_messages.append_to_sent",
                side_effect=OSError("connection reset"),
            ),
            patch.object(mail_tasks.sync_folder, "delay") as queue_sync,
        ):
            result = deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        self.assertFalse(result.archived)
        queue_sync.assert_not_called()
        self.assertTrue(self.delivery.file.closed)

    def test_an_account_with_no_sent_folder_reports_an_unarchived_copy(self):
        # append_to_sent returns quietly when there is no Sent folder, so
        # nothing raises - and the caller would otherwise tell the user the
        # copy landed somewhere that does not exist.
        self.sent.delete()
        with (
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch("workspace.mail.services.imap_messages.append_to_sent") as append,
        ):
            result = deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        self.assertFalse(result.archived)
        append.assert_not_called()

    def test_a_send_without_a_parent_flags_nothing(self):
        with (
            fake_imap() as server,
            patch(
                "workspace.mail.services.smtp.send_email", return_value=self.delivery
            ),
            patch("workspace.mail.services.imap_messages.append_to_sent"),
            patch.object(mail_tasks.sync_folder, "delay"),
        ):
            deliver_email(self.account, to=["bob@example.com"], subject="Hi")

        self.assertEqual(server.named("add_flags"), [])

    def test_an_smtp_failure_propagates(self):
        with (
            patch(
                "workspace.mail.services.smtp.send_email",
                side_effect=OSError("refused"),
            ),
            patch("workspace.mail.services.imap_messages.append_to_sent") as append,
        ):
            with self.assertRaises(OSError):
                deliver_email(self.account, to=["bob@example.com"], subject="Hi")
        append.assert_not_called()


class ReplyMarksItsParentAnsweredTests(TestCase):
    """Issue #1770: a reply sent from here left no mark on what it answered."""

    def setUp(self):
        self.user = User.objects.create_user(username="replier", password="pw")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="me@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="me@example.com",
        )
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
            remote_state={"highestmodseq": 7},
        )
        MailFolder.objects.create(
            account=self.account, name="Sent", display_name="Sent", folder_type="sent"
        )
        self.server = self.enterContext(fake_imap())
        uid = self.server.deliver("INBOX", flags=[r"\Seen"])
        self.parent = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=uid,
            message_id="<parent@example.com>",
            is_read=True,
        )
        self.enterContext(patch("workspace.mail.services.imap_messages.append_to_sent"))
        self.enterContext(patch.object(mail_tasks.sync_folder, "delay"))

    def _reply(self, parent_uuid, **smtp):
        with patch(
            "workspace.mail.services.smtp.send_email",
            **(smtp or {"return_value": sent_message()}),
        ):
            return deliver_email(
                self.account,
                to=["bob@example.com"],
                subject="Re: Hi",
                reply_message_id=parent_uuid,
            )

    def test_the_parent_is_answered_here_and_on_the_server(self):
        delivery = self._reply(self.parent.uuid)

        self.assertEqual(delivery.answered, self.parent.uuid)
        self.parent.refresh_from_db()
        self.assertTrue(self.parent.is_answered)
        self.assertEqual(
            self.server.flags("INBOX", self.parent.imap_uid),
            {r"\Seen", r"\Answered"},
        )

    def test_a_refused_flag_leaves_the_send_standing(self):
        self.server.fail("add_flags")

        delivery = self._reply(self.parent.uuid)

        self.assertTrue(delivery.archived)
        # Answered here all the same, until the next sync says otherwise.
        self.assertEqual(delivery.answered, self.parent.uuid)
        self.assertEqual(self.server.flags("INBOX", self.parent.imap_uid), {r"\Seen"})
        # The next sync reads the folder in full and puts the row right.
        self.inbox.refresh_from_db()
        self.assertIsNone(self.inbox.remote_state)

    def test_a_parent_moved_during_the_send_is_marked_where_it_now_is(self):
        archive = MailFolder.objects.create(
            account=self.account,
            name="Archive",
            display_name="Archive",
            folder_type="archive",
        )

        def archived_while_sending(**kwargs):
            new_uid = self.server.deliver("Archive", flags=[r"\Seen"])
            self.server.remove("INBOX", self.parent.imap_uid)
            MailMessage.objects.filter(pk=self.parent.pk).update(
                folder=archive, imap_uid=new_uid
            )
            return sent_message()

        delivery = self._reply(self.parent.uuid, side_effect=archived_while_sending)

        self.parent.refresh_from_db()
        self.assertEqual(delivery.answered, self.parent.uuid)
        self.assertEqual(self.parent.folder, archive)
        self.assertTrue(self.parent.is_answered)
        self.assertEqual(
            self.server.flags("Archive", self.parent.imap_uid),
            {r"\Seen", r"\Answered"},
        )

    def test_a_parent_deleted_during_the_send_is_left_alone(self):
        def deleted_while_sending(**kwargs):
            MailMessage.objects.filter(pk=self.parent.pk).update(
                deleted_at=timezone.now()
            )
            return sent_message()

        delivery = self._reply(self.parent.uuid, side_effect=deleted_while_sending)

        self.assertIsNone(delivery.answered)
        self.assertEqual(self.server.named("add_flags"), [])

    def test_a_reply_that_did_not_go_out_marks_nothing(self):
        with self.assertRaises(OSError):
            self._reply(self.parent.uuid, side_effect=OSError("refused"))

        self.parent.refresh_from_db()
        self.assertFalse(self.parent.is_answered)
        self.assertEqual(self.server.named("add_flags"), [])

    def test_a_parent_on_another_account_is_left_alone(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        other = MailAccount.objects.create(
            owner=stranger,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        folder = MailFolder.objects.create(
            account=other, name="INBOX", display_name="Inbox", folder_type="inbox"
        )
        theirs = MailMessage.objects.create(account=other, folder=folder, imap_uid=1)

        delivery = self._reply(theirs.uuid)

        self.assertIsNone(delivery.answered)
        theirs.refresh_from_db()
        self.assertFalse(theirs.is_answered)
        self.assertEqual(self.server.named("add_flags"), [])
