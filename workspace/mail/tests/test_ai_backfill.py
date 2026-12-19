from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from workspace.ai.models import AITask
from workspace.common.task_priority import BACKGROUND_PRIORITY
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
)
from workspace.mail.services import ai_backfill
from workspace.mail.services.ai_backfill import backfill_due_folders
from workspace.users.services.settings import set_setting

User = get_user_model()

# 17:30 UTC is 02:30 in Tokyo and 18:30 in Paris.
TOKYO_NIGHT = datetime(2026, 12, 6, 17, 30, tzinfo=UTC)


class BackfillTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="night", password="p")
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="n@x.com",
            imap_host="x",
            smtp_host="x",
            username="n@x.com",
        )
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            folder_type="inbox",
            last_sync_uid=4,
            ai_backfill_uid=3,
        )
        self.messages = [self._message(uid) for uid in (1, 2, 3, 4)]
        self.enterContext(patch("workspace.ai.client.is_ai_enabled", return_value=True))
        self.dispatch = self.enterContext(
            patch("workspace.ai.services.dispatch.dispatch")
        )

    def tearDown(self):
        cache.clear()

    def _message(self, uid, folder=None):
        return MailMessage.objects.create(
            account=self.account,
            folder=folder or self.inbox,
            imap_uid=uid,
            subject=f"Message {uid}",
            from_email="bob@example.test",
            date=timezone.now() + timedelta(seconds=uid),
        )

    def _backfill(self, at=TOKYO_NIGHT):
        with patch("django.utils.timezone.now", return_value=at):
            return backfill_due_folders()

    def _sent(self):
        """{task_type: [message uuids]} the backfill dispatched."""
        sent = {}
        for call in self.dispatch.call_args_list:
            self.assertEqual(call.kwargs["priority"], BACKGROUND_PRIORITY)
            sent.setdefault(call.kwargs["task_type"], []).extend(
                call.kwargs["input_data"]["message_uuids"]
            )
        return sent

    def _uuids(self, *messages):
        return [str(m.uuid) for m in messages]

    def test_sends_the_first_sync_messages_in_the_owners_night(self):
        self.assertEqual(self._backfill(), 1)

        newest_first = self._uuids(*reversed(self.messages[:3]))
        self.assertEqual(
            self._sent(),
            {
                AITask.TaskType.CLASSIFY: newest_first,
                AITask.TaskType.EXTRACT: newest_first,
            },
        )
        classify = self.dispatch.call_args_list[0].kwargs["input_data"]
        self.assertTrue(classify["suppress_notifications"])
        self.inbox.refresh_from_db()
        self.assertIsNone(self.inbox.ai_backfill_uid)

    def test_waits_for_the_owners_night(self):
        # 02:30 UTC is 11:30 in Tokyo.
        self.assertEqual(self._backfill(at=TOKYO_NIGHT - timedelta(hours=15)), 0)

        self.dispatch.assert_not_called()
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.ai_backfill_uid, 3)

    def test_runs_once(self):
        self._backfill()
        self.dispatch.reset_mock()

        self.assertEqual(self._backfill(), 0)
        self.dispatch.assert_not_called()

    def test_leaves_deleted_and_already_labelled_messages_out_of_classify(self):
        deleted, labelled, kept = self.messages[:3]
        deleted.deleted_at = timezone.now()
        deleted.save(update_fields=["deleted_at"])
        label = MailLabel.objects.create(owner=self.account.owner, name="Bills")
        MailMessageLabel.objects.create(message=labelled, label=label)

        self._backfill()

        sent = self._sent()
        self.assertEqual(sent[AITask.TaskType.CLASSIFY], self._uuids(kept))
        self.assertEqual(sent[AITask.TaskType.EXTRACT], self._uuids(kept, labelled))

    def test_sends_in_batches(self):
        with patch.object(ai_backfill, "BACKFILL_BATCH", 2):
            self._backfill()

        sizes = [
            len(call.kwargs["input_data"]["message_uuids"])
            for call in self.dispatch.call_args_list
        ]
        self.assertEqual(sizes, [2, 1, 2, 1])

    def test_follows_the_owners_settings(self):
        set_setting(self.user, "mail", "ai_classify", False)

        self._backfill()

        self.assertEqual(list(self._sent()), [AITask.TaskType.EXTRACT])

    def test_follows_the_folders_classify_exclusion(self):
        self.inbox.ai_classify_disabled = True
        self.inbox.save(update_fields=["ai_classify_disabled"])

        self._backfill()

        self.assertEqual(list(self._sent()), [AITask.TaskType.EXTRACT])

    def test_keeps_the_backlog_while_the_instance_has_no_ai(self):
        with patch("workspace.ai.client.is_ai_enabled", return_value=False):
            self.assertEqual(self._backfill(), 0)

        self.dispatch.assert_not_called()
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.ai_backfill_uid, 3)

    def test_skips_inactive_accounts(self):
        self.account.is_active = False
        self.account.save(update_fields=["is_active"])

        self.assertEqual(self._backfill(), 0)
        self.dispatch.assert_not_called()
