"""Drafts saved off the request: the rows a save writes, and the task that
brings the Drafts mailbox in line with them."""

import email
import email.policy
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone

from workspace.core.sse_registry import read_user_events
from workspace.mail import tasks as mail_tasks
from workspace.mail.models import (
    MailAccount,
    MailAttachment,
    MailDraft,
    MailFolder,
    MailMessage,
)
from workspace.mail.services import drafts
from workspace.mail.tests.imap_fake import FakeImapClient, fake_imap, raw_message

User = get_user_model()


class DraftTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="drafter", password="pw")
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
        )
        self.drafts = MailFolder.objects.create(
            account=self.account,
            name="Drafts",
            display_name="Drafts",
            folder_type="drafts",
        )
        self.server = self.enterContext(fake_imap())
        self.server.mailbox("Drafts")

    def tearDown(self):
        cache.clear()

    def _save(self, draft=None, **content):
        """Record a version and run the task it queues, as a worker would."""
        draft = draft or drafts.start_draft(self.account)
        with self.captureOnCommitCallbacks(execute=True):
            drafts.save_draft(draft, {"to": ["bob@example.com"], **content})
        draft.refresh_from_db()
        return draft

    def _discard(self, draft):
        with self.captureOnCommitCallbacks(execute=True):
            drafts.discard_draft(draft)

    def _stored(self):
        """The messages the Drafts mailbox holds, parsed, oldest first."""
        box = self.server.mailboxes["Drafts"]
        return [
            email.message_from_bytes(box.messages[uid].raw, policy=email.policy.default)
            for uid in self.server.uids("Drafts")
        ]

    def _subjects(self):
        return [str(message["Subject"]) for message in self._stored()]


class SaveDraftTests(DraftTestCase):
    def test_a_save_reaches_the_drafts_mailbox(self):
        draft = self._save(subject="Lunch", cc=["carol@example.com"])

        (stored,) = self._stored()
        self.assertEqual(stored["Subject"], "Lunch")
        self.assertEqual(stored["To"], "bob@example.com")
        self.assertEqual(stored["Cc"], "carol@example.com")
        self.assertEqual(stored["Message-ID"], draft.message_id)
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)
        self.assertEqual(draft.saved_revision, draft.revision)
        self.assertEqual(draft.copy.folder, self.drafts)
        self.assertEqual(draft.copy.subject, "Lunch")

    def test_a_save_writes_rows_and_queues_the_rest(self):
        """What a request waits on: no connection to the mail server."""
        draft = drafts.start_draft(self.account)

        with patch.object(mail_tasks.flush_draft, "delay") as queue:
            with self.captureOnCommitCallbacks(execute=True):
                drafts.save_draft(draft, {"subject": "Lunch"})

        queue.assert_called_once_with(str(draft.pk))
        self.assertEqual(self.server.connections, [])
        draft.refresh_from_db()
        self.assertEqual(draft.status, MailDraft.Status.PENDING)
        self.assertEqual((draft.revision, draft.saved_revision), (1, 0))

    def test_bcc_goes_into_the_header(self):
        self._save(bcc=["hidden@example.com"])

        (stored,) = self._stored()
        self.assertEqual(
            stored["Bcc"],
            "hidden@example.com",
            "a draft's Bcc has no home but the header - it is re-parsed from "
            "IMAP when reopened",
        )

    def test_threading_headers_come_from_the_stored_parent(self):
        parent = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=3,
            message_id="<parent@example.com>",
            references="<root@example.com>",
        )

        self._save(in_reply_to=str(parent.uuid))

        (stored,) = self._stored()
        self.assertEqual(stored["In-Reply-To"], "<parent@example.com>")
        self.assertEqual(
            stored["References"], "<root@example.com> <parent@example.com>"
        )

    def test_a_parent_on_another_account_is_ignored(self):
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
        theirs = MailMessage.objects.create(
            account=other, folder=folder, imap_uid=1, message_id="<theirs@example.com>"
        )

        self._save(in_reply_to=str(theirs.uuid))

        (stored,) = self._stored()
        self.assertIsNone(stored["In-Reply-To"])

    def test_the_attachments_of_a_stored_message_are_carried(self):
        source = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=8
        )
        attachment = MailAttachment.objects.create(
            message=source,
            filename="report.pdf",
            content_type="application/pdf",
            size=4,
            content=ContentFile(b"%PDF", name="report.pdf"),
        )

        self._save(attachments=[str(attachment.uuid)])

        (stored,) = self._stored()
        (part,) = [p for p in stored.iter_attachments()]
        self.assertEqual(part.get_filename(), "report.pdf")
        self.assertEqual(part.get_payload(decode=True), b"%PDF")


class SuccessiveSavesTests(DraftTestCase):
    def test_each_save_replaces_the_copy_before(self):
        draft = self._save(subject="One")
        first_copy = draft.copy

        draft = self._save(draft, subject="Two")

        self.assertEqual(self._subjects(), ["Two"])
        self.assertNotEqual(draft.copy, first_copy)
        first_copy.refresh_from_db()
        self.assertIsNotNone(first_copy.deleted_at)

    def test_a_refused_save_is_replaced_by_the_next(self):
        draft = self._save(subject="One")
        self.server.fail("append", times=1)

        draft = self._save(draft, subject="Two")

        self.assertEqual(draft.status, MailDraft.Status.FAILED)
        self.assertEqual(draft.failure, MailDraft.Failure.REFUSED)
        self.assertEqual(self._subjects(), ["One"])

        draft = self._save(draft, subject="Three")

        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)
        self.assertEqual(draft.failure, "")
        self.assertEqual(self._subjects(), ["Three"])

    def test_a_save_cut_off_after_its_append_leaves_no_copy_behind(self):
        """The copy before outlived the save that should have removed it: the
        next save takes it along with its own predecessor."""
        draft = self._save(subject="One")
        self.server.fail("uid_expunge", times=1)

        draft = self._save(draft, subject="Two")

        self.assertEqual(draft.failure, MailDraft.Failure.INCOMPLETE)
        self.assertEqual(draft.copy.subject, "Two")
        self.assertEqual(self._subjects(), ["One", "Two"])

        self._save(draft, subject="Three")

        self.assertEqual(self._subjects(), ["Three"])

    def test_the_catch_up_clears_the_copies_a_cut_off_save_left(self):
        draft = self._save(subject="One")
        self.server.fail("uid_expunge", times=1)
        draft = self._save(draft, subject="Two")
        MailDraft.objects.filter(pk=draft.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )

        with self.captureOnCommitCallbacks(execute=True):
            mail_tasks.retry_drafts()

        self.assertEqual(self._subjects(), ["Two"])
        draft.refresh_from_db()
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)

    def test_an_unreachable_server_fails_the_save(self):
        draft = drafts.start_draft(self.account)
        self.server.fail("append", OSError("connection reset"), times=1)

        draft = self._save(draft)

        self.assertEqual(draft.status, MailDraft.Status.FAILED)
        self.assertEqual(draft.failure, MailDraft.Failure.UNREACHABLE)
        self.assertEqual(self._stored(), [])

    def test_a_version_recorded_during_a_save_is_stored_after_it(self):
        draft = self._save(subject="One")
        append = FakeImapClient.append
        appended = []

        def save_again_meanwhile(client, *args, **kwargs):
            append(client, *args, **kwargs)
            if not appended:
                appended.append(True)
                drafts.save_draft(draft, {"subject": "Newest"})

        with patch.object(FakeImapClient, "append", save_again_meanwhile):
            draft = self._save(draft, subject="Two")

        self.assertEqual(self._subjects(), ["Newest"])
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)
        self.assertEqual(draft.saved_revision, draft.revision)
        self.assertEqual(draft.copy.subject, "Newest")

    def test_a_run_finding_the_draft_locked_leaves_it_to_the_holder(self):
        draft = drafts.start_draft(self.account)
        cache.add(f"mail:draft:{draft.pk}", "held", 60)

        draft = self._save(draft)

        self.assertEqual(draft.status, MailDraft.Status.PENDING)
        self.assertEqual(self._stored(), [])

    def test_attachments_no_longer_readable_fail_the_save(self):
        draft = self._save(attachments=[str(uuid.uuid4())])

        self.assertEqual(draft.failure, MailDraft.Failure.ATTACHMENT_GONE)
        self.assertEqual(self._stored(), [])

    def test_a_drafts_folder_gone_since_fails_the_save(self):
        draft = drafts.start_draft(self.account)
        self.drafts.delete()

        draft = self._save(draft)

        self.assertEqual(draft.failure, MailDraft.Failure.NO_DRAFTS_FOLDER)

    def test_an_inactive_owner_is_left_alone(self):
        draft = drafts.start_draft(self.account)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        draft = self._save(draft)

        self.assertEqual(draft.status, MailDraft.Status.PENDING)
        self.assertEqual(self.server.connections, [])

    def test_an_attachment_failing_to_read_fails_the_save(self):
        draft = drafts.start_draft(self.account)

        with patch(
            "workspace.mail.services.smtp.build_draft_message",
            side_effect=OSError("disk gone"),
        ):
            draft = self._save(draft)

        self.assertEqual(draft.status, MailDraft.Status.FAILED)
        self.assertEqual(draft.failure, MailDraft.Failure.ATTACHMENT_GONE)

    def test_an_inactive_account_is_left_alone(self):
        draft = drafts.start_draft(self.account)
        self.account.is_active = False
        self.account.save(update_fields=["is_active"])

        draft = self._save(draft)

        self.assertEqual(draft.status, MailDraft.Status.PENDING)
        self.assertEqual(self.server.connections, [])


class TakeOverTests(DraftTestCase):
    def _stored_draft(self, message_id="<thunderbird@example.com>", subject="Theirs"):
        uid = self.server.deliver(
            "Drafts", raw=raw_message(subject=subject, message_id=message_id)
        )
        return MailMessage.objects.create(
            account=self.account,
            folder=self.drafts,
            imap_uid=uid,
            message_id=message_id,
            subject=subject,
            is_draft=True,
        )

    def test_the_draft_gets_a_message_id_of_its_own(self):
        """The stored one was written by anyone: its copies go by UID, never
        by a Message-ID another message may share."""
        stored = self._stored_draft()

        draft = drafts.take_over(stored)

        self.assertNotEqual(draft.message_id, stored.message_id)
        self.assertEqual(draft.copy, stored)
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)

    def test_the_first_save_replaces_the_stored_draft(self):
        stored = self._stored_draft(message_id="")

        self._save(drafts.take_over(stored), subject="Mine")

        self.assertEqual(self._subjects(), ["Mine"])

    def test_a_take_over_racing_another_goes_on_with_its_draft(self):
        stored = self._stored_draft()
        first = drafts.take_over(stored)

        with patch.object(MailDraft.objects, "filter") as lookup:
            lookup.return_value.first.return_value = None
            second = drafts.take_over(stored)

        self.assertEqual(second, first)
        self.assertEqual(MailDraft.objects.count(), 1)

    def test_taking_over_twice_goes_on_with_the_same_draft(self):
        stored = self._stored_draft()

        self.assertEqual(drafts.take_over(stored), drafts.take_over(stored))


class SupersedeTests(DraftTestCase):
    def setUp(self):
        super().setUp()
        self.other = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="second@example.com",
        )
        self.other_drafts = MailFolder.objects.create(
            account=self.other,
            name="Drafts",
            display_name="Drafts",
            folder_type="drafts",
        )
        self.moved_from = self._save(subject="On the first account")

    def _move(self):
        draft = drafts.start_draft(self.other)
        MailDraft.objects.filter(pk=draft.pk).update(supersedes=self.moved_from)
        draft.refresh_from_db()
        return self._save(draft, subject="Moved")

    def test_the_first_draft_goes_once_the_new_one_is_stored(self):
        self._move()

        self.assertFalse(MailDraft.objects.filter(pk=self.moved_from.pk).exists())
        self.assertEqual(self._subjects(), ["Moved"])

    def test_the_first_draft_stays_while_the_new_one_is_not_stored(self):
        self.server.fail("append", times=1)

        moved = self._move()

        self.assertEqual(moved.status, MailDraft.Status.FAILED)
        self.moved_from.refresh_from_db()
        self.assertFalse(self.moved_from.discarded)
        self.assertEqual(self._subjects(), ["On the first account"])

    def test_discarding_the_new_draft_takes_the_first_along(self):
        self.server.fail("append", times=1)
        moved = self._move()

        self._discard(moved)

        self.assertEqual(self._stored(), [])
        self.assertFalse(MailDraft.objects.exists())


class DiscardTests(DraftTestCase):
    def test_every_copy_goes_and_the_draft_with_them(self):
        draft = self._save(subject="One")
        copy = draft.copy

        self._discard(draft)

        self.assertEqual(self._stored(), [])
        self.assertFalse(MailDraft.objects.filter(pk=draft.pk).exists())
        copy.refresh_from_db()
        self.assertIsNotNone(copy.deleted_at)

    def test_the_copies_leave_the_listing_before_the_server_answers(self):
        draft = self._save(subject="One")

        with patch.object(mail_tasks.flush_draft, "delay"):
            with self.captureOnCommitCallbacks(execute=True):
                drafts.discard_draft(draft)

        self.assertFalse(
            MailMessage.objects.filter(
                folder=self.drafts, deleted_at__isnull=True
            ).exists()
        )
        self.drafts.refresh_from_db()
        self.assertEqual(self.drafts.message_count, 0)
        self.assertEqual(len(self._stored()), 1)

    def test_a_discard_during_a_save_takes_the_copy_it_stored(self):
        draft = self._save(subject="One")
        append = FakeImapClient.append

        def discard_meanwhile(client, *args, **kwargs):
            append(client, *args, **kwargs)
            drafts.discard_draft(draft)

        with (
            patch.object(FakeImapClient, "append", discard_meanwhile),
            self.captureOnCommitCallbacks(execute=True),
        ):
            drafts.save_draft(draft, {"subject": "Two"})

        self.assertEqual(self._stored(), [])
        self.assertFalse(
            MailMessage.objects.filter(
                folder=self.drafts, deleted_at__isnull=True
            ).exists()
        )

    def test_a_taken_over_draft_goes_by_its_uid(self):
        uid = self.server.deliver("Drafts", raw=raw_message(subject="Theirs"))
        stored = MailMessage.objects.create(
            account=self.account, folder=self.drafts, imap_uid=uid, is_draft=True
        )

        self._discard(drafts.take_over(stored))

        self.assertEqual(self._stored(), [])

    def test_a_removal_the_server_refused_is_tried_again(self):
        """The copies are out of the listing already, and no sync brings back
        a retired row: dropping the draft would leave its copy hidden on the
        server for good."""
        draft = self._save(subject="One")
        self.server.fail("uid_expunge", times=1)

        self._discard(draft)

        draft.refresh_from_db()
        self.assertTrue(draft.discarded)
        self.assertEqual(draft.status, MailDraft.Status.FAILED)
        self.assertEqual(len(self._stored()), 1)

        self._age(draft)
        with self.captureOnCommitCallbacks(execute=True):
            mail_tasks.retry_drafts()

        self.assertEqual(self._stored(), [])
        self.assertFalse(MailDraft.objects.filter(pk=draft.pk).exists())

    def _age(self, draft):
        MailDraft.objects.filter(pk=draft.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )


class RetryDraftsTests(DraftTestCase):
    def _age(self, draft):
        MailDraft.objects.filter(pk=draft.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )

    def _retry(self):
        with self.captureOnCommitCallbacks(execute=True):
            return mail_tasks.retry_drafts()["queued"]

    def test_a_save_whose_queue_failed_is_queued_again(self):
        draft = drafts.start_draft(self.account)
        with patch.object(
            mail_tasks.flush_draft, "delay", side_effect=ConnectionError("broker")
        ):
            draft = self._save(draft, subject="Lunch")
        self.assertEqual(draft.status, MailDraft.Status.PENDING)

        self.assertEqual(self._retry(), 0, "too recent: its task may be on its way")
        self._age(draft)
        self.assertEqual(self._retry(), 1)

        draft.refresh_from_db()
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)
        self.assertEqual(self._subjects(), ["Lunch"])

    def test_a_save_skipped_behind_a_run_that_died_is_stored(self):
        draft = drafts.start_draft(self.account)
        cache.add(f"mail:draft:{draft.pk}", "held by a dead worker", 60)
        draft = self._save(draft, subject="Lunch")
        cache.clear()

        self._age(draft)
        self._retry()

        draft.refresh_from_db()
        self.assertEqual(draft.status, MailDraft.Status.COMPLETED)

    def test_an_unreachable_server_is_tried_again(self):
        self.server.fail("append", OSError("connection reset"), times=1)
        draft = self._save(subject="Lunch")
        self.assertEqual(draft.failure, MailDraft.Failure.UNREACHABLE)

        self._age(draft)
        self._retry()

        self.assertEqual(self._subjects(), ["Lunch"])

    def test_a_refusal_waits_for_the_next_save(self):
        self.server.fail("append", times=1)
        draft = self._save(subject="Lunch")

        self._age(draft)

        self.assertEqual(self._retry(), 0)

    def test_a_stored_draft_is_left_alone(self):
        draft = self._save(subject="Lunch")

        self._age(draft)

        self.assertEqual(self._retry(), 0)


class AnnounceSavesTests(DraftTestCase):
    """The save was answered before: only an event says how it ended."""

    def _told(self, user=None):
        events, _position = read_user_events("mail", (user or self.user).pk)
        return [(event["type"], event["data"]) for _at, event in events]

    def _news(self, verb, draft):
        return (
            f"mail.draft.{verb}",
            {"uuid": str(draft.pk), "account": str(self.account.pk)},
        )

    def _retry(self, draft):
        MailDraft.objects.filter(pk=draft.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )
        with self.captureOnCommitCallbacks(execute=True):
            mail_tasks.retry_drafts()

    def test_a_save_that_landed_is_announced_to_the_owner_alone(self):
        stranger = User.objects.create_user(username="stranger", password="pw")

        draft = self._save()

        self.assertEqual(self._told(), [self._news("saved", draft)])
        self.assertEqual(self._told(stranger), [])

    def test_each_refused_save_is_announced(self):
        self.server.fail("append", times=2)

        draft = self._save(subject="One")
        draft = self._save(draft, subject="Two")

        self.assertEqual(self._told(), [self._news("save_failed", draft)] * 2)

    def test_a_drafts_folder_gone_since_is_announced(self):
        draft = drafts.start_draft(self.account)
        self.drafts.delete()

        self._save(draft)

        self.assertEqual(self._told(), [self._news("save_failed", draft)])

    def test_a_server_out_of_reach_is_announced_once_then_the_save_it_takes(self):
        self.server.fail("append", OSError("connection reset"), times=2)

        draft = self._save()
        self._retry(draft)
        self.assertEqual(self._told(), [self._news("save_failed", draft)])

        self._retry(draft)

        self.assertEqual(
            self._told(),
            [self._news("save_failed", draft), self._news("saved", draft)],
        )

    def test_a_save_overtaken_by_a_newer_one_is_no_news(self):
        draft = drafts.start_draft(self.account)

        def refuse_after_a_newer_save(*args, **kwargs):
            MailDraft.objects.filter(pk=draft.pk).update(revision=5)
            raise OSError("connection reset")

        with patch.object(FakeImapClient, "append", refuse_after_a_newer_save):
            drafts.save_draft(draft, {"subject": "Old"}, queue=False)
            with self.captureOnCommitCallbacks(execute=True):
                drafts.flush_draft(str(draft.pk))

        self.assertEqual(self._told(), [])

    def test_older_copies_left_on_the_server_are_not_a_failed_save(self):
        draft = self._save(subject="One")
        self.server.fail("uid_expunge", times=1)

        draft = self._save(draft, subject="Two")

        self.assertEqual(draft.failure, MailDraft.Failure.INCOMPLETE)
        self.assertEqual(self._told(), [self._news("saved", draft)])

    def test_a_removal_the_server_refused_is_not_a_failed_save(self):
        draft = self._save()
        self.server.fail("uid_expunge", times=1)

        self._discard(draft)

        self.assertEqual(self._told(), [self._news("saved", draft)])


class PruneDraftsTests(DraftTestCase):
    def test_drafts_nobody_saved_for_a_month_go_and_their_copies_stay(self):
        stale = self._save(subject="Old")
        fresh = self._save(subject="New")
        MailDraft.objects.filter(pk=stale.pk).update(
            updated_at=timezone.now() - timedelta(days=31)
        )

        mail_tasks.prune_drafts()

        self.assertEqual(list(MailDraft.objects.all()), [fresh])
        self.assertEqual(self._subjects(), ["Old", "New"])
