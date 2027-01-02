import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase

from workspace.ai.tests.agents import tool_context
from workspace.ai.tool_registry import ToolError
from workspace.mail.ai_tools import (
    DeleteEmailParams,
    LabelEmailParams,
    ListMailAccountScopedParams,
    MailToolProvider,
    MarkEmailParams,
    MoveEmailParams,
    ReadEmailParams,
)
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
)
from workspace.mail.services.imap_messages import MoveUnconfirmed

User = get_user_model()


class MailTriageToolsTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="triager", password="pw")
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
        self.archive = MailFolder.objects.create(
            account=self.account,
            name="Archive",
            display_name="Archive",
            folder_type="archive",
        )
        self.trash = MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )
        self.message = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=1,
            subject="Invoice",
            from_email="alice@example.com",
        )
        self.tools = MailToolProvider()

    def tearDown(self):
        cache.clear()

    def _call(self, tool, *params):
        return tool(tool_context(user=self.user), *params)


class ListFoldersAndLabelsTests(MailTriageToolsTestCase):
    def test_folders_are_listed_with_their_counts(self):
        MailFolder.objects.filter(pk=self.inbox.pk).update(
            message_count=12, unread_count=3
        )
        result = self._call(self.tools.list_folders, ListMailAccountScopedParams())
        folders = {entry["name"]: entry for entry in json.loads(result)}
        self.assertEqual(set(folders), {"Inbox", "Archive", "Trash"})
        self.assertEqual(folders["Inbox"]["unread"], 3)
        self.assertEqual(folders["Inbox"]["type"], "inbox")

    def test_labels_are_the_users_own(self):
        MailLabel.objects.filter(owner=self.user, name="Urgent").update(unread_count=2)
        MailLabel.objects.create(owner=self.user, name="Mine", position=99)
        stranger = User.objects.create_user(username="stranger", password="x")
        MailLabel.objects.create(owner=stranger, name="Theirs")

        labels = json.loads(self._call(self.tools.list_labels))
        names = [entry["name"] for entry in labels]
        self.assertIn("Mine", names)
        self.assertNotIn("Theirs", names)
        self.assertEqual(names[0], "Urgent")
        self.assertEqual(labels[0]["unread"], 2)

    def test_no_label_is_reported(self):
        self.user.mail_labels.all().delete()
        self.assertEqual(self._call(self.tools.list_labels), "No mail labels defined.")

    def test_no_account_is_reported(self):
        self.account.delete()
        with self.assertRaisesMessage(ToolError, "No active mail account"):
            self._call(self.tools.list_folders, ListMailAccountScopedParams())


class UnreachableMessageTests(MailTriageToolsTestCase):
    """A message out of reach fails the call, whichever tool names it."""

    def _tools_naming(self, message_uuid):
        return {
            "read_email": (self.tools.read_email, ReadEmailParams(uuid=message_uuid)),
            "mark_email": (
                self.tools.mark_email,
                MarkEmailParams(uuid=message_uuid, action="read"),
            ),
            "move_email": (
                self.tools.move_email,
                MoveEmailParams(uuid=message_uuid, folder="Archive"),
            ),
            "delete_email": (
                self.tools.delete_email,
                DeleteEmailParams(uuid=message_uuid),
            ),
            "label_email": (
                self.tools.label_email,
                LabelEmailParams(uuid=message_uuid, label="Urgent"),
            ),
        }

    def _assert_unreachable(self, message_uuid):
        for name, (tool, params) in self._tools_naming(message_uuid).items():
            with self.subTest(tool=name), self.assertRaises(ToolError) as caught:
                self._call(tool, params)
            self.assertEqual(
                caught.exception.reason, "Email not found or access denied."
            )
            self.assertFalse(caught.exception.retryable)

    def test_an_unknown_message(self):
        import uuid as uuid_mod

        self._assert_unreachable(uuid_mod.uuid4())

    def test_another_users_message(self):
        stranger = User.objects.create_user(username="stranger", password="pw")
        account = MailAccount.objects.create(
            owner=stranger,
            email="stranger@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="stranger@example.com",
        )
        folder = MailFolder.objects.create(
            account=account, name="INBOX", display_name="Inbox", folder_type="inbox"
        )
        theirs = MailMessage.objects.create(
            account=account, folder=folder, imap_uid=1, subject="Private"
        )
        self._assert_unreachable(theirs.uuid)


class MarkEmailTests(MailTriageToolsTestCase):
    def test_starring_updates_the_row_and_the_server(self):
        with patch("workspace.mail.services.imap_messages.star_message") as star:
            result = self._call(
                self.tools.mark_email,
                MarkEmailParams(uuid=self.message.uuid, action="starred"),
            )
        self.message.refresh_from_db()
        self.assertTrue(self.message.is_starred)
        self.assertIn("is now starred", result)
        star.assert_called_once()

    def test_marking_read_refreshes_the_folder_counts(self):
        MailFolder.objects.filter(pk=self.inbox.pk).update(unread_count=99)
        with patch("workspace.mail.services.imap_messages.mark_read"):
            self._call(
                self.tools.mark_email,
                MarkEmailParams(uuid=self.message.uuid, action="read"),
            )
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.unread_count, 0)

    def test_an_imap_failure_is_reported_but_the_local_flag_holds(self):
        with patch(
            "workspace.mail.services.imap_messages.mark_unread",
            side_effect=OSError("connection reset"),
        ):
            result = self._call(
                self.tools.mark_email,
                MarkEmailParams(uuid=self.message.uuid, action="unread"),
            )
        self.message.refresh_from_db()
        self.assertFalse(self.message.is_read)
        self.assertIn("is now unread here, but", result)

    def test_unknown_message(self):
        import uuid as uuid_mod

        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.mark_email,
                MarkEmailParams(uuid=uuid_mod.uuid4(), action="read"),
            )
        self.assertEqual(caught.exception.reason, "Email not found or access denied.")


class MoveEmailTests(MailTriageToolsTestCase):
    def test_move_by_folder_name(self):
        with patch(
            "workspace.mail.services.imap_messages.move_message", return_value=900
        ) as move:
            result = self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="archive"),
            )
        self.message.refresh_from_db()
        self.assertEqual(self.message.folder, self.archive)
        self.assertIn("moved to Archive", result)
        self.assertEqual(move.call_args.args[2], self.archive)

    def test_unknown_folder_lists_nothing_and_moves_nothing(self):
        with (
            patch(
                "workspace.mail.services.imap_messages.move_message", return_value=900
            ) as move,
            self.assertRaises(ToolError) as caught,
        ):
            self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="Nowhere"),
            )
        self.assertIn("Call list_folders", caught.exception.reason)
        move.assert_not_called()
        self.message.refresh_from_db()
        self.assertEqual(self.message.folder, self.inbox)

    def test_a_failed_imap_move_leaves_the_row_where_it_was(self):
        # Moving the row while the server still holds the message in its old
        # folder makes the next sync soft-delete a message nobody deleted.
        with (
            patch(
                "workspace.mail.services.imap_messages.move_message",
                side_effect=Exception("IMAP COPY failed"),
            ),
            self.assertRaises(ToolError) as caught,
        ):
            self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="Archive"),
            )
        self.message.refresh_from_db()
        self.assertEqual(self.message.folder, self.inbox)
        self.assertIn("did not complete the move", caught.exception.reason)
        self.assertTrue(caught.exception.retryable)

    def test_a_move_that_may_have_happened_is_not_to_be_retried(self):
        with (
            patch(
                "workspace.mail.services.imap_messages.move_message",
                side_effect=MoveUnconfirmed("EXPUNGE failed"),
            ),
            self.assertRaises(ToolError) as caught,
        ):
            self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="Archive"),
            )
        self.assertFalse(caught.exception.retryable)
        self.assertIn("in both", caught.exception.reason)
        self.assertNotIn("Nothing was changed", caught.exception.reason)

    def test_a_move_the_database_did_not_record_is_not_reported_as_undone(self):
        with (
            patch(
                "workspace.mail.services.imap_messages.move_message", return_value=900
            ) as move,
            patch(
                "workspace.mail.services.triage.refresh_folders_counts_bulk",
                side_effect=OperationalError("database is locked"),
            ),
            self.assertRaises(ToolError) as caught,
        ):
            self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="Archive"),
            )
        move.assert_called_once()
        self.assertFalse(caught.exception.retryable)
        self.assertIn("may have gone through", caught.exception.reason)
        self.assertNotIn("Nothing was changed", caught.exception.reason)

    def test_moving_to_the_current_folder_is_a_no_op(self):
        with patch(
            "workspace.mail.services.imap_messages.move_message", return_value=900
        ) as move:
            result = self._call(
                self.tools.move_email,
                MoveEmailParams(uuid=self.message.uuid, folder="Inbox"),
            )
        self.assertIn("already in Inbox", result)
        move.assert_not_called()


class DeleteEmailTests(MailTriageToolsTestCase):
    def test_delete_moves_to_the_trash_folder(self):
        with patch(
            "workspace.mail.services.imap_messages.move_message", return_value=900
        ) as move:
            result = self._call(
                self.tools.delete_email, DeleteEmailParams(uuid=self.message.uuid)
            )
        self.message.refresh_from_db()
        self.assertEqual(self.message.folder, self.trash)
        self.assertIsNone(self.message.deleted_at)
        self.assertIn("moved to Trash", result)
        self.assertEqual(move.call_args.args[2], self.trash)

    def test_without_a_trash_folder_nothing_is_expunged(self):
        self.trash.delete()
        with (
            patch("workspace.mail.services.imap_messages.move_message") as move,
            patch("workspace.mail.services.imap_messages.delete_message") as hard,
            self.assertRaises(ToolError) as caught,
        ):
            self._call(
                self.tools.delete_email, DeleteEmailParams(uuid=self.message.uuid)
            )
        self.assertIn("no trash folder", caught.exception.reason)
        move.assert_not_called()
        hard.assert_not_called()
        self.message.refresh_from_db()
        self.assertEqual(self.message.folder, self.inbox)


class LabelEmailTests(MailTriageToolsTestCase):
    def setUp(self):
        super().setUp()
        # Every account is seeded with a default set of labels.
        self.label = MailLabel.objects.get(owner=self.account.owner, name="Urgent")

    def test_add_and_remove(self):
        result = self._call(
            self.tools.label_email,
            LabelEmailParams(uuid=self.message.uuid, label="urgent", action="add"),
        )
        self.assertIn("Labelled", result)
        self.assertTrue(
            MailMessageLabel.objects.filter(
                message=self.message, label=self.label
            ).exists()
        )

        result = self._call(
            self.tools.label_email,
            LabelEmailParams(uuid=self.message.uuid, label="Urgent", action="remove"),
        )
        self.assertIn("Removed", result)
        self.assertFalse(
            MailMessageLabel.objects.filter(
                message=self.message, label=self.label
            ).exists()
        )

    def test_adding_twice_is_harmless(self):
        params = LabelEmailParams(uuid=self.message.uuid, label="Urgent")
        self._call(self.tools.label_email, params)
        result = self._call(self.tools.label_email, params)
        self.assertIn("already carried", result)
        self.assertEqual(
            MailMessageLabel.objects.filter(message=self.message).count(), 1
        )

    def test_unknown_label(self):
        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.label_email,
                LabelEmailParams(uuid=self.message.uuid, label="Nope"),
            )
        self.assertIn("Call list_labels", caught.exception.reason)

    def test_another_users_label_is_not_reachable(self):
        stranger = User.objects.create_user(username="stranger", password="x")
        MailLabel.objects.create(owner=stranger, name="Foreign")
        with self.assertRaises(ToolError) as caught:
            self._call(
                self.tools.label_email,
                LabelEmailParams(uuid=self.message.uuid, label="Foreign"),
            )
        self.assertIn("No label named", caught.exception.reason)

    def test_label_unread_count_is_refreshed(self):
        self.message.is_read = False
        self.message.save(update_fields=["is_read"])
        self._call(
            self.tools.label_email,
            LabelEmailParams(uuid=self.message.uuid, label="Urgent"),
        )
        self.label.refresh_from_db()
        self.assertEqual(self.label.unread_count, 1)
