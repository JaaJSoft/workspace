from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from imapclient.exceptions import IMAPClientError

from workspace.ai.models import AITask
from workspace.mail.models import MailAccount, MailFolder
from workspace.mail.services.imap_sync import sync_folder_messages
from workspace.mail.tests.imap_fake import FakeImapServer, fake_imap
from workspace.users.services.settings import set_setting

User = get_user_model()


class SyncExtractDispatchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="s", password="p")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="s@x.com",
            imap_host="x",
            imap_port=993,
            smtp_host="x",
            smtp_port=587,
        )
        # Synced before: a first pass dispatches nothing to the AI.
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
            last_sync_uid=1,
        )

    def tearDown(self):
        cache.clear()

    def _run_sync(self, dispatch_side_effect=None, folder=None, server=None):
        """Sync one new message; returns the AI dispatch mock."""
        folder = folder or self.folder
        with (
            fake_imap(server) as server,
            patch("workspace.calendar.services.ics_processor.process_calendar_emails"),
            patch("workspace.ai.client.is_ai_enabled", return_value=True),
            patch(
                "workspace.ai.services.dispatch.dispatch",
                side_effect=dispatch_side_effect,
            ) as mock_dispatch,
        ):
            server.deliver(folder.name, uid=folder.last_sync_uid + 1)
            sync_folder_messages(self.account, folder)
            return mock_dispatch

    def test_both_dispatched_by_default(self):
        mock_dispatch = self._run_sync()
        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        self.assertIn(AITask.TaskType.CLASSIFY, task_types)
        self.assertIn(AITask.TaskType.EXTRACT, task_types)

    def test_only_classify_dispatched_when_extract_disabled(self):
        set_setting(self.user, "mail", "ai_extract", False)
        mock_dispatch = self._run_sync()
        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        self.assertIn(AITask.TaskType.CLASSIFY, task_types)
        self.assertNotIn(AITask.TaskType.EXTRACT, task_types)

    def test_only_extract_dispatched_when_classify_disabled(self):
        set_setting(self.user, "mail", "ai_classify", False)
        mock_dispatch = self._run_sync()
        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        self.assertNotIn(AITask.TaskType.CLASSIFY, task_types)
        self.assertIn(AITask.TaskType.EXTRACT, task_types)

    def test_neither_dispatched_when_both_disabled(self):
        set_setting(self.user, "mail", "ai_classify", False)
        set_setting(self.user, "mail", "ai_extract", False)
        mock_dispatch = self._run_sync()
        mock_dispatch.assert_not_called()

    def test_extract_still_dispatched_when_classify_dispatch_raises(self):
        # If the classify dispatch blows up, extract must still run - they're
        # independently gated AND independently wrapped.
        def dispatch_side_effect(*args, **kwargs):
            if kwargs.get("task_type") == AITask.TaskType.CLASSIFY:
                raise RuntimeError("classify dispatch failed")
            return None

        mock_dispatch = self._run_sync(dispatch_side_effect)

        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        # Both attempted, classify failed but extract was still called.
        self.assertEqual(
            task_types, [AITask.TaskType.CLASSIFY, AITask.TaskType.EXTRACT]
        )

    def test_nothing_dispatched_for_folders_that_receive_no_new_mail(self):
        for folder_type in ("sent", "drafts", "spam", "trash"):
            with self.subTest(folder_type=folder_type):
                folder = MailFolder.objects.create(
                    account=self.account,
                    name=folder_type,
                    folder_type=folder_type,
                    last_sync_uid=1,
                )
                self._run_sync(folder=folder).assert_not_called()

    # Regression for #1757: a first pass imports up to 200 messages of every
    # folder and leaves them to the nightly backfill, at the lowest priority.
    def test_a_first_sync_leaves_its_messages_to_the_nightly_backfill(self):
        folder = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="other"
        )
        self.assertTrue(folder.receives_new_mail)

        self._run_sync(folder=folder).assert_not_called()

        folder.refresh_from_db()
        self.assertEqual(folder.ai_backfill_uid, 1)

    def test_a_uidvalidity_reset_leaves_its_messages_to_the_nightly_backfill(self):
        self.folder.uid_validity = 111
        self.folder.save(update_fields=["uid_validity"])
        server = FakeImapServer()
        server.mailbox("INBOX").uidvalidity = 222

        self._run_sync(server=server).assert_not_called()

        self.folder.refresh_from_db()
        self.assertEqual(self.folder.ai_backfill_uid, 2)

    def test_mail_after_an_empty_first_sync_is_dispatched(self):
        folder = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="other"
        )
        server = FakeImapServer()
        server.mailbox("Archive")
        with fake_imap(server):
            sync_folder_messages(self.account, folder)
        folder.refresh_from_db()
        self.assertEqual(folder.last_sync_uid, 0)
        self.assertIsNotNone(folder.first_synced_at)

        mock_dispatch = self._run_sync(folder=folder, server=server)

        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        self.assertEqual(
            task_types, [AITask.TaskType.CLASSIFY, AITask.TaskType.EXTRACT]
        )
        folder.refresh_from_db()
        self.assertIsNone(folder.ai_backfill_uid)

    def test_a_first_pass_cut_short_stays_a_first_pass(self):
        folder = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="other"
        )
        server = FakeImapServer()
        server.mailbox("Archive")
        server.fail("search", times=1)
        with (
            fake_imap(server),
            self.assertLogs("workspace.mail.services.imap_sync", level="ERROR"),
            self.assertRaises(IMAPClientError),
        ):
            sync_folder_messages(self.account, folder)
        folder.refresh_from_db()
        self.assertIsNone(folder.first_synced_at)

        self._run_sync(folder=folder, server=server).assert_not_called()

        folder.refresh_from_db()
        self.assertEqual(folder.ai_backfill_uid, 1)
        self.assertIsNotNone(folder.first_synced_at)

    def test_an_incremental_sync_leaves_nothing_to_the_backfill(self):
        self._run_sync()

        self.folder.refresh_from_db()
        self.assertIsNone(self.folder.ai_backfill_uid)

    def test_no_backfill_for_a_first_sync_of_sent_mail(self):
        folder = MailFolder.objects.create(
            account=self.account, name="Sent", folder_type="sent"
        )

        self._run_sync(folder=folder)

        folder.refresh_from_db()
        self.assertIsNone(folder.ai_backfill_uid)

    def test_mail_after_the_first_sync_is_dispatched(self):
        folder = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="other"
        )
        server = FakeImapServer()
        server.mailbox("Archive")
        self._run_sync(folder=folder, server=server).assert_not_called()

        mock_dispatch = self._run_sync(folder=folder, server=server)

        task_types = [c.kwargs.get("task_type") for c in mock_dispatch.call_args_list]
        self.assertEqual(
            task_types, [AITask.TaskType.CLASSIFY, AITask.TaskType.EXTRACT]
        )
