import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.common.task_priority import INTERACTIVE_PRIORITY
from workspace.mail import tasks as mail_tasks
from workspace.mail.models import MailAccount

User = get_user_model()


class MailAccountSyncViewTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="sync-view", password="x")
        self.client.force_authenticate(self.user)
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="sync@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="sync@example.com",
        )
        self.url = f"/api/v1/mail/accounts/{self.account.uuid}/sync"

    def test_queues_the_account_sync_at_interactive_priority(self):
        with (
            mock.patch.object(mail_tasks.sync_single_account, "apply_async") as queue,
            mock.patch("workspace.mail.services.imap_sync.sync_account") as sync,
        ):
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.content, b"")
        queue.assert_called_once_with(
            args=[str(self.account.uuid)], priority=INTERACTIVE_PRIORITY
        )
        sync.assert_not_called()

    def _read(self):
        return self.client.get(f"/api/v1/mail/accounts/{self.account.uuid}").json()

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_a_finished_sync_moves_the_updated_at_of_the_account(self):
        """What a caller waits on: the answer carries nothing to compare."""

        def fake_sync(account):
            account.last_sync_at = timezone.now()
            account.save(update_fields=["last_sync_at", "updated_at"])

        before = self._read()
        with mock.patch(
            "workspace.mail.services.imap_sync.sync_account", side_effect=fake_sync
        ):
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 202)
        after = self._read()
        self.assertNotEqual(after["updated_at"], before["updated_at"])
        self.assertIsNotNone(after["last_sync_at"])

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_a_failed_sync_stores_its_error_on_the_account(self):
        with mock.patch(
            "workspace.mail.services.imap_sync.sync_account",
            side_effect=OSError("connection refused"),
        ):
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 202)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "connection refused")
        self.assertEqual(self._read()["last_sync_error"], "connection refused")

    def test_a_broker_failure_is_503(self):
        with mock.patch.object(
            mail_tasks.sync_single_account,
            "apply_async",
            side_effect=ConnectionError("broker down"),
        ):
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.data, {"detail": "Sync could not be queued"})

    def test_an_inactive_account_is_not_queued(self):
        self.account.is_active = False
        self.account.save(update_fields=["is_active"])
        with mock.patch.object(mail_tasks.sync_single_account, "apply_async") as queue:
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.data, {"detail": "Account is inactive"})
        queue.assert_not_called()

    def test_another_users_account_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="sync-other", password="x")
        self.client.force_authenticate(other)
        with mock.patch.object(mail_tasks.sync_single_account, "apply_async") as queue:
            hidden = self.client.post(self.url)
            unknown = self.client.post(f"/api/v1/mail/accounts/{uuid.uuid4()}/sync")

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        queue.assert_not_called()
