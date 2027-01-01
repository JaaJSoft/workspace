import json
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.ai.tests.agents import tool_context
from workspace.ai.tool_registry import ToolError
from workspace.mail.ai_tools import (
    READ_MAX_CHARS,
    ListMailAccountScopedParams,
    MailToolProvider,
    ReadEmailParams,
)
from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.users.services.settings import set_setting

User = get_user_model()


class ReadEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tzmail", password="pw")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="tz@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="tz@example.com",
        )
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )

    def tearDown(self):
        cache.clear()

    def test_date_rendered_in_user_timezone(self):
        # 23:30 UTC on Jan 31 is already Feb 1 in Paris.
        msg = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=1,
            subject="Boundary",
            date=datetime(2026, 1, 31, 23, 30, tzinfo=UTC),
            from_name="Ext",
            from_email="ext@example.com",
        )
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        result = MailToolProvider().read_email(
            tool_context(user=self.user), ReadEmailParams(uuid=str(msg.uuid))
        )
        self.assertIn("Date: 2026-02-01 00:30", result)

    def _read(self, body, **args):
        msg, _ = MailMessage.objects.update_or_create(
            account=self.account,
            folder=self.inbox,
            imap_uid=2,
            defaults={"subject": "Contract", "body_text": body},
        )
        return MailToolProvider().read_email(
            tool_context(user=self.user), ReadEmailParams(uuid=msg.uuid, **args)
        )

    def test_a_body_that_fits_is_returned_whole_without_a_note(self):
        body = "a" * (READ_MAX_CHARS - 4) + " end"

        result = self._read(body)

        self.assertTrue(result.endswith("\n\n" + body))
        self.assertNotIn("Truncated", result)

    def test_a_longer_body_says_it_is_cut_and_reads_on_from_the_offset(self):
        first, rest = "a" * READ_MAX_CHARS, "the clause at the end"

        result = self._read(first + rest)

        self.assertTrue(result.endswith("\n\n" + first))
        self.assertIn(f"of {len(first + rest)} are shown", result)
        self.assertIn(f"offset={READ_MAX_CHARS}", result)

        result = self._read(first + rest, offset=READ_MAX_CHARS)

        self.assertTrue(result.endswith("\n\n" + rest))
        self.assertNotIn("Truncated", result)

    def test_an_offset_past_the_end_is_refused_with_the_length(self):
        with self.assertRaises(ToolError) as caught:
            self._read("short", offset=5)

        self.assertIn("5 characters long", caught.exception.reason)


class ListFoldersMergeTests(TestCase):
    """The AI must not be offered an alias as a move target."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="aimerge", email="aimerge@test.com", password="pass123"
        )
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.trash = MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
            message_count=3,
            unread_count=1,
        )
        self.corbeille = MailFolder.objects.create(
            account=self.account,
            name="Corbeille",
            display_name="Corbeille",
            folder_type="trash",
            alias_of=self.trash,
            message_count=4,
            unread_count=2,
        )

    def tearDown(self):
        cache.clear()

    def test_alias_uuid_resolves_to_its_canonical(self):
        """A uuid the model captured before a merge must still name a folder.

        list_folders stops offering the alias, but nothing invalidates a uuid
        the model is already holding from an earlier call.
        """
        from workspace.mail.ai_tools import _resolve_folder

        folder, error = _resolve_folder(self.account, str(self.corbeille.uuid))

        self.assertIsNone(error)
        self.assertEqual(folder, self.trash)

    def test_alias_name_is_not_a_target(self):
        """Its name was never offered, so it must not resolve either."""
        from workspace.mail.ai_tools import _resolve_folder

        folder, error = _resolve_folder(self.account, "Corbeille")

        self.assertIsNone(folder)
        self.assertIn("No folder named", error)

    def test_canonical_name_still_resolves(self):
        from workspace.mail.ai_tools import _resolve_folder

        folder, error = _resolve_folder(self.account, "Trash")

        self.assertIsNone(error)
        self.assertEqual(folder, self.trash)

    def test_listing_skips_aliases_and_sums_the_group(self):
        raw = MailToolProvider().list_folders(
            tool_context(user=self.user),
            ListMailAccountScopedParams(account="user@example.com"),
        )
        folders = json.loads(raw)

        names = {f["name"] for f in folders}
        self.assertNotIn("Corbeille", names)
        trash = next(f for f in folders if f["name"] == "Trash")
        self.assertEqual(trash["messages"], 7)
        self.assertEqual(trash["unread"], 3)

    def test_search_emails_reports_the_canonical_folder_name(self):
        from workspace.mail.ai_tools import SearchEmailsParams

        MailMessage.objects.create(
            account=self.account,
            folder=self.corbeille,
            imap_uid=1,
            subject="quarterly invoice",
        )
        raw = MailToolProvider().search_emails(
            tool_context(user=self.user), SearchEmailsParams(query="invoice")
        )
        results = json.loads(raw)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["folder"], "Trash")

    def test_read_email_reports_the_canonical_folder_name(self):
        msg = MailMessage.objects.create(
            account=self.account,
            folder=self.corbeille,
            imap_uid=2,
            subject="hi",
            from_name="Ext",
            from_email="ext@example.com",
        )
        result = MailToolProvider().read_email(
            tool_context(user=self.user), ReadEmailParams(uuid=str(msg.uuid))
        )
        self.assertIn("Folder: Trash", result)

    def test_resolve_folder_does_not_offer_the_alias_as_a_target(self):
        from workspace.mail.ai_tools import _resolve_folder

        folder, error = _resolve_folder(self.account, "Corbeille")
        self.assertIsNone(folder)
        self.assertIn("No folder named", error)
