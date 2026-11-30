from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail.models import MailAccount, MailFolder, MailMessage

User = get_user_model()

URL = "/api/v1/mail/messages"


class UnifiedInboxTestMixin:
    """Shared setup: two accounts with inbox folders and messages."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="mailuser",
            email="mail@test.com",
            password="pass123",
        )
        self.other_user = User.objects.create_user(
            username="other",
            email="other@test.com",
            password="pass123",
        )

        # --- user accounts ---
        self.account1 = MailAccount.objects.create(
            owner=self.user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )
        self.account2 = MailAccount.objects.create(
            owner=self.user,
            email="bob@work.com",
            imap_host="imap.work.com",
            smtp_host="smtp.work.com",
            username="bob@work.com",
        )

        # --- other user account ---
        self.other_account = MailAccount.objects.create(
            owner=self.other_user,
            email="eve@evil.com",
            imap_host="imap.evil.com",
            smtp_host="smtp.evil.com",
            username="eve@evil.com",
        )

        # --- inbox folders ---
        self.inbox1 = MailFolder.objects.create(
            account=self.account1,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.inbox2 = MailFolder.objects.create(
            account=self.account2,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.other_inbox = MailFolder.objects.create(
            account=self.other_account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )

        # --- non-inbox folder ---
        self.sent1 = MailFolder.objects.create(
            account=self.account1,
            name="Sent",
            display_name="Sent",
            folder_type="sent",
        )

        now = timezone.now()

        # Messages in account1 inbox
        self.msg1 = MailMessage.objects.create(
            account=self.account1,
            folder=self.inbox1,
            imap_uid=1,
            subject="Hello from account1",
            date=now,
            is_read=False,
        )
        self.msg2 = MailMessage.objects.create(
            account=self.account1,
            folder=self.inbox1,
            imap_uid=2,
            subject="Read message",
            date=now,
            is_read=True,
        )

        # Message in account2 inbox
        self.msg3 = MailMessage.objects.create(
            account=self.account2,
            folder=self.inbox2,
            imap_uid=1,
            subject="Hello from account2",
            date=now,
            is_read=False,
            is_starred=True,
        )

        # Message in sent folder (should NOT appear in unified inbox)
        self.msg_sent = MailMessage.objects.create(
            account=self.account1,
            folder=self.sent1,
            imap_uid=1,
            subject="Sent message",
            date=now,
        )

        # Message from other user (should NOT appear)
        self.msg_other = MailMessage.objects.create(
            account=self.other_account,
            folder=self.other_inbox,
            imap_uid=1,
            subject="Other user message",
            date=now,
        )

        # Soft-deleted message (should NOT appear)
        self.msg_deleted = MailMessage.objects.create(
            account=self.account1,
            folder=self.inbox1,
            imap_uid=99,
            subject="Deleted",
            date=now,
            deleted_at=now,
        )


class UnifiedInboxListTests(UnifiedInboxTestMixin, APITestCase):
    """Tests for GET /api/v1/mail/messages?folder_type=inbox"""

    INBOX = {"folder_type": "inbox"}

    def _subjects(self, resp):
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.content)
        return {m["subject"] for m in resp.data}

    def test_unauthenticated_rejected(self):
        resp = self.client.get(URL, self.INBOX)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_messages_from_all_inbox_folders(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {**self.INBOX, "count": "true"})
        self.assertEqual(
            self._subjects(resp),
            {"Hello from account1", "Read message", "Hello from account2"},
        )
        self.assertEqual(resp["X-Total-Count"], "3")
        self.assertEqual(
            {m["account"]["email"] for m in resp.data},
            {"alice@example.com", "bob@work.com"},
        )

    def test_excludes_non_inbox_folders(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, self.INBOX)
        self.assertNotIn("Sent message", self._subjects(resp))

    def test_excludes_other_user_messages(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, self.INBOX)
        self.assertNotIn("Other user message", self._subjects(resp))

    def test_excludes_soft_deleted_messages(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, self.INBOX)
        self.assertNotIn("Deleted", self._subjects(resp))

    def test_several_folder_types(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {"folder_type": "inbox,sent"})
        self.assertEqual(len(self._subjects(resp)), 4)

    def test_unknown_folder_type_returns_400(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {"folder_type": "all"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder_type", resp.data)

    def test_filter_unread(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {**self.INBOX, "read": "false"})
        self.assertEqual(
            self._subjects(resp), {"Hello from account1", "Hello from account2"}
        )
        self.assertTrue(all(not m["is_read"] for m in resp.data))

    def test_filter_starred(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {**self.INBOX, "starred": "true"})
        self.assertEqual(self._subjects(resp), {"Hello from account2"})

    def test_filter_read_true_lists_the_read_messages_only(self):
        """Regression: a boolean was read by truthiness, so the string
        "false" applied the filter "true" asks for. Each value keeps its half."""
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {**self.INBOX, "read": "true"})
        self.assertEqual(self._subjects(resp), {"Read message"})

    def test_filter_read_takes_zero_and_one(self):
        self.client.force_authenticate(self.user)
        unread = self.client.get(URL, {**self.INBOX, "read": "0"})
        read = self.client.get(URL, {**self.INBOX, "read": "1"})
        self.assertEqual(len(self._subjects(unread)), 2)
        self.assertEqual(self._subjects(read), {"Read message"})

    def test_malformed_boolean_returns_400(self):
        self.client.force_authenticate(self.user)
        for parameter in ("read", "starred", "has_attachments"):
            resp = self.client.get(URL, {**self.INBOX, parameter: "maybe"})
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn(parameter, resp.data)

    def test_filter_search(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {**self.INBOX, "q": "account2"})
        self.assertEqual(self._subjects(resp), {"Hello from account2"})

    def test_paging_is_said_by_headers(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, self.INBOX)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsInstance(resp.data, list)
        self.assertEqual(resp["X-Has-More"], "false")
        self.assertNotIn("X-Total-Count", resp)

    def test_no_accounts_returns_empty(self):
        """User with no mail accounts gets an empty result."""
        user_no_mail = User.objects.create_user(
            username="nomail",
            email="nomail@test.com",
            password="pass123",
        )
        self.client.force_authenticate(user_no_mail)
        resp = self.client.get(URL, {**self.INBOX, "count": "true"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, [])
        self.assertEqual(resp["X-Total-Count"], "0")

    def test_without_a_filter_lists_every_message_of_the_callers_accounts(self):
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL)
        self.assertEqual(
            self._subjects(resp),
            {
                "Hello from account1",
                "Read message",
                "Hello from account2",
                "Sent message",
            },
        )

    def test_malformed_offset_returns_400(self):
        """A paging value that cannot be read must not crash the view with a
        500, nor answer a page the caller did not ask for."""
        self.client.force_authenticate(self.user)
        for offset in ("abc", "-3"):
            resp = self.client.get(URL, {**self.INBOX, "offset": offset})
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn("offset", resp.data)

    def test_malformed_limit_returns_400(self):
        self.client.force_authenticate(self.user)
        for limit in ("abc", "0", "-3", "1001"):
            resp = self.client.get(URL, {**self.INBOX, "limit": limit})
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn("limit", resp.data)

    def test_malformed_folder_returns_400(self):
        """A non-UUID folder must not crash with ValidationError -> 500."""
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {"folder": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder", resp.data)

    def test_malformed_label_returns_400(self):
        """Same as above for ?label=."""
        self.client.force_authenticate(self.user)
        resp = self.client.get(URL, {"label": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("label", resp.data)
