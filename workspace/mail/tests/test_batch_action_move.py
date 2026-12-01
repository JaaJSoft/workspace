"""Regression tests for the batch move action.

Pin down that an IMAP move failure leaves the local row pointing at its
original folder, otherwise DB and IMAP go out of sync: the next reconcile
would soft-delete the message that's still actually present on the server.
"""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.services import bulk_triage
from workspace.mail.services.counts import refresh_folders_counts_bulk
from workspace.mail.tests.imap_fake import BARE, FULL, fake_imap

User = get_user_model()

URL = "/api/v1/mail/messages/batch"


def _move(client, messages, folder):
    return client.post(
        URL,
        {
            "action": "edit",
            "uuids": [str(message.uuid) for message in messages],
            "data": {"folder": str(getattr(folder, "uuid", folder))},
        },
        format="json",
    )


class BatchMoveMixin:
    def setUp(self):
        self.user = User.objects.create_user(username="moveuser", password="pass")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.account.set_password("secret")
        self.account.save()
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
        self.msg = MailMessage.objects.create(
            account=self.account,
            folder=self.inbox,
            imap_uid=42,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)


class BatchMoveIMAPFailureTests(BatchMoveMixin, TestCase):
    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_imap_move_failure_leaves_folder_unchanged(self, mock_move):
        """If move_message raises, the message must stay in its source folder
        on the DB side: updating msg.folder optimistically and never rolling
        back creates a split-brain that the next sync mishandles."""
        mock_move.side_effect = RuntimeError("IMAP MOVE timeout")

        resp = _move(self.client, [self.msg], self.archive)

        self.assertEqual(resp.status_code, 200)
        # The answer leaves this message out: the move did not actually happen.
        self.assertEqual(resp.data, [])

        self.msg.refresh_from_db()
        self.assertEqual(
            self.msg.folder_id,
            self.inbox.pk,
            "Message must remain in source folder when IMAP move fails",
        )

    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_imap_move_success_updates_folder(self, mock_move):
        """Sanity check: when move_message succeeds, the folder is updated."""
        mock_move.return_value = 900

        resp = _move(self.client, [self.msg], self.archive)

        self.assertEqual(resp.status_code, 200)
        (row,) = resp.data
        self.assertEqual(row["uuid"], str(self.msg.uuid))
        self.assertEqual(row["folder"]["uuid"], str(self.archive.uuid))
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.folder_id, self.archive.pk)

    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_a_message_already_in_the_folder_is_left_out(self, mock_move):
        already = MailMessage.objects.create(
            account=self.account, folder=self.archive, imap_uid=7
        )

        resp = _move(self.client, [already, self.msg], self.archive)

        self.assertEqual([row["uuid"] for row in resp.data], [str(self.msg.uuid)])
        mock_move.assert_called_once()

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_a_move_and_a_flag_in_one_request(self, mock_move, mock_store):
        uid = self.msg.imap_uid
        calls = []
        mock_store.side_effect = lambda *args: calls.append("store")
        mock_move.side_effect = lambda *args: calls.append("move") or 900

        resp = self.client.post(
            URL,
            {
                "action": "edit",
                "uuids": [str(self.msg.uuid)],
                "data": {"folder": str(self.archive.uuid), "is_read": True},
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        (row,) = resp.data
        self.assertEqual(
            (row["folder"]["uuid"], row["is_read"]), (str(self.archive.uuid), True)
        )
        # The flag goes to the mailbox the message is in, before it leaves:
        # the copy carries it, whether or not the server says where it went.
        _account, folder, uids, _flag, _value = mock_store.call_args.args
        self.assertEqual((folder.pk, uids), (self.inbox.pk, [uid]))
        self.assertEqual(calls, ["store", "move"])

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    @patch("workspace.mail.services.imap_messages.move_message")
    def test_a_message_whose_move_was_refused_is_left_out(self, mock_move, _store):
        """It took the flag, but the answer is the messages the whole request
        went through for: one still in its folder is not one of them."""
        mock_move.side_effect = RuntimeError("IMAP MOVE timeout")

        resp = self.client.post(
            URL,
            {
                "action": "edit",
                "uuids": [str(self.msg.uuid)],
                "data": {"folder": str(self.archive.uuid), "is_starred": True},
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])
        self.msg.refresh_from_db()
        self.assertEqual(
            (self.msg.folder_id, self.msg.is_starred), (self.inbox.pk, True)
        )


def _repoint_fails(after=0):
    """Make the UPDATE re-pointing a moved row fail, past the first *after*."""
    seen = []

    def wrapper(execute, sql, params, many, context):
        if sql.startswith('UPDATE "mail_mailmessage" SET "folder_id"'):
            seen.append(sql)
            if len(seen) > after:
                raise OperationalError("database is locked")
        return execute(sql, params, many, context)

    return connection.execute_wrapper(wrapper)


@patch("workspace.mail.services.imap_messages.move_message", return_value=900)
class LocalFailureAfterTheServerMoveTests(BatchMoveMixin, TestCase):
    """The server moved the message, then writing it here failed: that is no
    refusal of the server, whose retry would MOVE a UID that is gone."""

    def setUp(self):
        super().setUp()
        self.client.raise_request_exception = False

    def test_the_batch_answers_500_not_a_refused_message(self, _server_move):
        with _repoint_fails():
            resp = _move(self.client, [self.msg], self.archive)

        self.assertEqual(resp.status_code, 500)

    def test_the_message_patch_answers_500_not_502(self, _server_move):
        with _repoint_fails():
            resp = self.client.patch(
                f"/api/v1/mail/messages/{self.msg.uuid}",
                {"folder": str(self.archive.uuid)},
                format="json",
            )

        self.assertEqual(resp.status_code, 500)

    def test_the_message_delete_answers_500_not_502(self, _server_move):
        MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )

        with _repoint_fails():
            resp = self.client.delete(f"/api/v1/mail/messages/{self.msg.uuid}")

        self.assertEqual(resp.status_code, 500)

    def test_the_folders_touched_before_the_failure_are_counted_again(
        self, _server_move
    ):
        _server_move.side_effect = [900, 901]
        MailMessage.objects.create(account=self.account, folder=self.inbox, imap_uid=43)
        refresh_folders_counts_bulk([self.inbox.pk, self.archive.pk])

        with _repoint_fails(after=1):
            resp = _move(self.client, list(MailMessage.objects.all()), self.archive)

        self.assertEqual(resp.status_code, 500)
        self.inbox.refresh_from_db()
        self.archive.refresh_from_db()
        self.assertEqual((self.inbox.message_count, self.archive.message_count), (1, 1))


class InterruptedBatchCountersTests(BatchMoveMixin, TestCase):
    """A request stopped midway (a worker timeout raises SystemExit) still
    counts again the folders the messages moved so far left and entered."""

    def setUp(self):
        super().setUp()
        self.second = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=43
        )
        refresh_folders_counts_bulk([self.inbox.pk, self.archive.pk])

    def _assert_one_moved(self):
        self.inbox.refresh_from_db()
        self.archive.refresh_from_db()
        self.assertEqual((self.inbox.message_count, self.archive.message_count), (1, 1))

    @patch("workspace.mail.services.imap_messages.move_message")
    def test_move_messages(self, move):
        move.side_effect = [900, SystemExit(1)]

        with self.assertRaises(SystemExit):
            bulk_triage.move_messages([self.msg, self.second], self.archive)

        self._assert_one_moved()

    @patch("workspace.mail.services.imap_messages.move_message")
    def test_file_messages(self, move):
        move.side_effect = [900, SystemExit(1)]

        with self.assertRaises(SystemExit):
            bulk_triage.file_messages([self.msg, self.second], "archive")

        self._assert_one_moved()


class BatchAcrossAccountsTests(BatchMoveMixin, TestCase):
    """A selection of the unified inbox, each message on its account's server."""

    def setUp(self):
        super().setUp()
        self.second = MailAccount.objects.create(
            owner=self.user,
            email="second@example.com",
            imap_host="imap.second.example",
            smtp_host="smtp.second.example",
            username="second@example.com",
        )
        self.second_inbox = MailFolder.objects.create(
            account=self.second, name="INBOX", folder_type="inbox"
        )
        self.second_trash = MailFolder.objects.create(
            account=self.second, name="Trash", folder_type="trash"
        )
        self.trash = MailFolder.objects.create(
            account=self.account, name="Trash", folder_type="trash"
        )
        self.second_msg = MailMessage.objects.create(
            account=self.second, folder=self.second_inbox, imap_uid=5
        )

    def _refusing(self, account):
        def move_message(asked, message, target):
            if asked == account:
                raise OSError("connection refused")
            return 900

        return patch(
            "workspace.mail.services.imap_messages.move_message",
            side_effect=move_message,
        )

    def test_delete_answers_the_messages_of_the_server_that_took_them(self):
        with self._refusing(self.second):
            resp = self.client.post(
                URL,
                {
                    "action": "delete",
                    "uuids": [str(self.second_msg.uuid), str(self.msg.uuid)],
                },
                format="json",
            )

        self.assertEqual(resp.status_code, 200, resp.content)
        (row,) = resp.data
        self.assertEqual(row["uuid"], str(self.msg.uuid))
        self.assertEqual(row["folder"]["type"], "trash")
        self.msg.refresh_from_db()
        self.second_msg.refresh_from_db()
        self.assertEqual(self.msg.folder_id, self.trash.pk)
        self.assertEqual(self.second_msg.folder_id, self.second_inbox.pk)

    def test_a_move_takes_the_messages_of_the_folders_account_only(self):
        with self._refusing(None) as move_message:
            resp = _move(self.client, [self.msg, self.second_msg], self.archive)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual([row["uuid"] for row in resp.data], [str(self.msg.uuid)])
        move_message.assert_called_once()
        self.second_msg.refresh_from_db()
        self.assertEqual(self.second_msg.folder_id, self.second_inbox.pk)

    def test_a_message_deleted_for_good_from_the_trash_is_still_answered(self):
        trashed = MailMessage.objects.create(
            account=self.account, folder=self.trash, imap_uid=9
        )
        with (
            self._refusing(None),
            patch("workspace.mail.services.imap_messages.delete_message") as expunge,
        ):
            resp = self.client.post(
                URL,
                {"action": "delete", "uuids": [str(trashed.uuid), str(self.msg.uuid)]},
                format="json",
            )

        # As it was: left out, it would read like one the server refused.
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(
            [row["uuid"] for row in resp.data], [str(trashed.uuid), str(self.msg.uuid)]
        )
        expunge.assert_called_once()
        trashed.refresh_from_db()
        self.assertIsNotNone(trashed.deleted_at)


class BatchMoveOnTheServerTests(BatchMoveMixin, TestCase):
    """The batch move, down to the mailboxes the messages end up in."""

    # A message another mail program flagged in the Inbox without expunging.
    OTHER_DELETED_UID = 7

    def _server(self, capabilities=FULL):
        server = self.enterContext(fake_imap(capabilities=capabilities))
        server.deliver("INBOX", uid=self.OTHER_DELETED_UID, flags=[r"\Deleted"])
        server.deliver("INBOX", uid=42)
        server.deliver("INBOX", uid=43)
        server.deliver("Archive", uid=899)
        return server

    def _move_both(self):
        self.second = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=43
        )
        return _move(self.client, [self.msg, self.second], self.archive)

    def assert_both_moved(self, server):
        self.assertEqual(server.uids("INBOX"), [self.OTHER_DELETED_UID])
        self.assertEqual(server.uids("Archive"), [899, 900, 901])
        moved = MailMessage.objects.filter(folder=self.archive, deleted_at__isnull=True)
        self.assertEqual(sorted(moved.values_list("imap_uid", flat=True)), [900, 901])
        self.assertFalse(MailMessage.objects.filter(folder=self.inbox).exists())

    def test_moves_with_the_move_command_over_one_connection(self):
        server = self._server()

        resp = self._move_both()

        self.assertEqual(len(resp.data), 2)
        self.assert_both_moved(server)
        self.assertEqual(len(server.named("move")), 2)
        self.assertEqual(server.named("copy", "expunge", "uid_expunge"), [])
        (connection,) = server.connections
        self.assertTrue(connection.closed)

    def test_without_move_the_expunge_takes_the_moved_messages_alone(self):
        """Issue #1513: a plain EXPUNGE also removed every other message of
        the mailbox flagged ``\\Deleted``."""
        server = self._server(capabilities=BARE | {"UIDPLUS"})

        resp = self._move_both()

        self.assertEqual(len(resp.data), 2)
        self.assert_both_moved(server)
        self.assertEqual(
            server.named("uid_expunge"), [("uid_expunge", [42]), ("uid_expunge", [43])]
        )
        self.assertEqual(server.named("expunge"), [])

    def test_a_refused_move_leaves_the_messages_where_they_are(self):
        server = self._server()
        server.fail("move")

        resp = self._move_both()

        self.assertEqual(resp.data, [])
        self.assertEqual(server.uids("INBOX"), [self.OTHER_DELETED_UID, 42, 43])
        self.assertEqual(server.uids("Archive"), [899])
        self.assertEqual(MailMessage.objects.filter(folder=self.inbox).count(), 2)


class BatchMoveMergeTests(APITestCase):
    """POST /api/v1/mail/messages/batch moving into a merged target."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="batchmerge", email="batchmerge@test.com", password="pass123"
        )
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.trash = MailFolder.objects.create(
            account=self.account,
            name="Trash",
            display_name="Trash",
            folder_type="trash",
        )
        self.corbeille = MailFolder.objects.create(
            account=self.account,
            name="Corbeille",
            display_name="Corbeille",
            folder_type="trash",
            alias_of=self.trash,
        )
        self.client.force_authenticate(self.user)

    def _message(self, folder, uid):
        return MailMessage.objects.create(
            account=self.account, folder=folder, imap_uid=uid, subject="m"
        )

    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_alias_target_files_into_the_canonical(self, move):
        msg = self._message(self.inbox, 1)

        resp = _move(self.client, [msg], self.corbeille)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data[0]["folder"]["uuid"], str(self.trash.uuid))
        msg.refresh_from_db()
        self.assertEqual(msg.folder_id, self.trash.pk)

    @patch("workspace.mail.services.imap_messages.move_message", return_value=900)
    def test_move_within_the_group_does_nothing(self, move):
        """The message is already in the logical folder; no IMAP round trip."""
        msg = self._message(self.corbeille, 2)

        resp = _move(self.client, [msg], self.trash)

        self.assertEqual(resp.data, [])
        move.assert_not_called()
        msg.refresh_from_db()
        self.assertEqual(msg.folder_id, self.corbeille.pk)


class BatchMoveForeignTargetTests(BatchMoveMixin, TestCase):
    """Another user's folder answers exactly like a folder that does not exist."""

    def _move_to(self, target_uuid):
        return _move(self.client, [self.msg], target_uuid)

    def test_foreign_target_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="moveother", password="pass")
        other_account = MailAccount.objects.create(
            owner=other,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )
        foreign = MailFolder.objects.create(
            account=other_account, name="Archive", folder_type="archive"
        )

        absent = uuid.uuid4()

        hidden = self._move_to(foreign.uuid)
        unknown = self._move_to(absent)

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("folder", hidden.data["data"])
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.folder_id, self.inbox.pk)
