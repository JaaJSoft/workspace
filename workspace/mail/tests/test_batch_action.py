import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.mail.models import (
    MailAccount,
    MailFolder,
    MailLabel,
    MailMessage,
    MailMessageLabel,
)
from workspace.mail.services import bulk_triage
from workspace.mail.tests.imap_fake import fake_imap

User = get_user_model()

PARAMETER_LIMIT = 50
URL = "/api/v1/mail/messages/batch"

# The body each flag change takes.
FLAGS = {
    "mark_read": {"is_read": True},
    "mark_unread": {"is_read": False},
    "star": {"is_starred": True},
    "unstar": {"is_starred": False},
}


def _account(owner, email):
    return MailAccount.objects.create(
        owner=owner,
        email=email,
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username=email,
    )


def _batch(client, action, messages, data=None):
    body = {
        "action": action,
        "uuids": [str(getattr(message, "uuid", message)) for message in messages],
    }
    if data is not None:
        body["data"] = data
    return client.post(URL, body, format="json")


class BatchActionLargeSelectionTests(TestCase):
    """A selection of more messages than SQLite binds in one statement."""

    def setUp(self):
        self.user = User.objects.create_user(username="batchuser", password="pass")
        self.account = _account(self.user, "user@example.com")
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.messages = MailMessage.objects.bulk_create(
            MailMessage(
                account=self.account, folder=self.inbox, imap_uid=uid, is_read=False
            )
            for uid in range(1, PARAMETER_LIMIT * 2 + 1)
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_marks_the_whole_selection_read(self, _set_uids_flag):
        with sqlite_parameter_limit(PARAMETER_LIMIT):
            resp = _batch(self.client, "edit", self.messages, FLAGS["mark_read"])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), len(self.messages))
        unread = MailMessage.objects.filter(folder=self.inbox, is_read=False)
        self.assertFalse(unread.exists())

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_query_count_does_not_grow_with_the_selection(self, _set_uids_flag):
        def queries(messages):
            with CaptureQueriesContext(connection) as captured:
                resp = _batch(self.client, "edit", messages, FLAGS["star"])
            self.assertEqual(resp.status_code, 200)
            return len(captured)

        queries(self.messages[:1])
        self.assertEqual(queries(self.messages[:2]), queries(self.messages[:20]))


class TwoMessageBatchMixin:
    def setUp(self):
        self.user = User.objects.create_user(username="syncuser", password="pass")
        self.account = _account(self.user, "user@example.com")
        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.messages = [
            MailMessage.objects.create(
                account=self.account, folder=self.inbox, imap_uid=uid
            )
            for uid in (1, 2)
        ]
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _post(self, flag):
        return _batch(self.client, "edit", self.messages, FLAGS[flag])


class BatchFlagAnswerTests(TwoMessageBatchMixin, TestCase):
    """A flag the server refused is still applied locally, as for one message."""

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_answers_the_messages_as_they_now_are_in_the_order_asked(self, _store):
        self.messages.reverse()

        resp = self._post("star")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [row["uuid"] for row in resp.data], [str(m.uuid) for m in self.messages]
        )
        self.assertEqual([row["is_starred"] for row in resp.data], [True, True])
        self.assertNotIn("X-Has-More", resp)

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_a_refusal_keeps_the_local_flag_and_leaves_the_messages_out(self, store):
        store.side_effect = OSError("connection reset")

        resp = self._post("mark_read")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])
        self.assertFalse(
            MailMessage.objects.filter(folder=self.inbox, is_read=False).exists()
        )

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_two_flags_in_one_request(self, _store):
        resp = _batch(
            self.client, "edit", self.messages, {"is_read": True, "is_starred": True}
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), 2)
        self.assertEqual(
            list(
                MailMessage.objects.filter(folder=self.inbox).values_list(
                    "is_read", "is_starred"
                )
            ),
            [(True, True), (True, True)],
        )

    @patch("workspace.mail.services.imap_messages.set_uids_flag")
    def test_marking_read_moves_the_unread_counters(self, _store):
        label = MailLabel.objects.create(owner=self.account.owner, name="Work")
        MailMessageLabel.objects.create(message=self.messages[0], label=label)
        MailFolder.objects.filter(pk=self.inbox.pk).update(unread_count=2)
        MailLabel.objects.filter(pk=label.pk).update(unread_count=1)

        self._post("mark_read")

        self.inbox.refresh_from_db()
        label.refresh_from_db()
        self.assertEqual((self.inbox.unread_count, label.unread_count), (0, 0))


class BatchServerCallsOutsideATransactionTests(TwoMessageBatchMixin, TestCase):
    """The servers are asked outside any transaction: on SQLite one would hold
    the write lock of the whole instance for every round trip."""

    def _depths_during(self, server_call, answer, action, data):
        depths = []

        def call(*args):
            depths.append(len(connection.atomic_blocks))
            return answer

        baseline = len(connection.atomic_blocks)
        with patch(server_call, side_effect=call):
            resp = _batch(self.client, action, self.messages, data)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertTrue(depths)
        return baseline, depths

    def test_a_flag(self):
        baseline, depths = self._depths_during(
            "workspace.mail.services.imap_messages.set_uids_flag",
            None,
            "edit",
            {"is_read": True},
        )
        self.assertEqual(depths, [baseline])

    def test_a_move(self):
        MailFolder.objects.create(
            account=self.account,
            name="Archive",
            display_name="Archive",
            folder_type="archive",
        )
        baseline, depths = self._depths_during(
            "workspace.mail.services.imap_messages.move_message",
            None,
            "archive",
            None,
        )
        self.assertEqual(depths, [baseline] * 2)


class BatchRequestTests(TwoMessageBatchMixin, TestCase):
    """What the request must hold before anything is asked of a server."""

    def setUp(self):
        super().setUp()
        patcher = patch("workspace.mail.services.imap_messages.set_uids_flag")
        self.store = patcher.start()
        self.addCleanup(patcher.stop)

    def assertNothingDone(self):
        self.store.assert_not_called()
        self.assertFalse(MailMessage.objects.filter(is_read=True).exists())

    def test_one_unknown_uuid_refuses_the_lot(self):
        absent = uuid.uuid4()

        resp = _batch(self.client, "edit", [*self.messages, absent], FLAGS["mark_read"])

        self.assertEqual(resp.status_code, 400)
        self.assertIn(str(absent), resp.data["uuids"][0])
        self.assertNothingDone()

    def test_other_users_message_refuses_the_lot_like_an_unknown_one(self):
        other = User.objects.create_user(username="batchother", password="pass")
        other_account = _account(other, "other@example.com")
        other_inbox = MailFolder.objects.create(
            account=other_account, name="INBOX", folder_type="inbox"
        )
        foreign = MailMessage.objects.create(
            account=other_account, folder=other_inbox, imap_uid=1
        )
        absent = uuid.uuid4()

        hidden = _batch(
            self.client, "edit", [*self.messages, foreign], FLAGS["mark_read"]
        )
        unknown = _batch(
            self.client, "edit", [*self.messages, absent], FLAGS["mark_read"]
        )

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.assertNothingDone()
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_read)

    def test_a_deleted_message_refuses_the_lot_like_an_unknown_one(self):
        from django.utils import timezone

        MailMessage.objects.filter(pk=self.messages[1].pk).update(
            deleted_at=timezone.now()
        )

        resp = self._post("mark_read")

        self.assertEqual(resp.status_code, 400)
        self.assertIn(str(self.messages[1].uuid), resp.data["uuids"][0])
        self.assertNothingDone()

    def test_unknown_action_400(self):
        resp = _batch(self.client, "mark_read", self.messages)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("action", resp.data)
        self.assertNothingDone()

    def test_edit_without_a_change_400(self):
        missing = _batch(self.client, "edit", self.messages)
        empty = _batch(self.client, "edit", self.messages, {})
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(empty.status_code, 400)
        self.assertIn("data", missing.data)
        self.assertIn("data", empty.data)
        self.assertNothingDone()

    def test_no_uuid_400(self):
        resp = _batch(self.client, "edit", [], FLAGS["mark_read"])
        self.assertEqual(resp.status_code, 400)
        self.assertIn("uuids", resp.data)

    def test_a_uuid_listed_twice_400(self):
        resp = _batch(self.client, "edit", [self.messages[0]] * 2, FLAGS["mark_read"])
        self.assertEqual(resp.status_code, 400)
        self.assertIn("uuids", resp.data)
        self.assertNothingDone()

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(user=None)
        resp = self._post("mark_read")
        self.assertIn(resp.status_code, (401, 403))
        self.assertNothingDone()


class BatchLabelTests(TwoMessageBatchMixin, TestCase):
    """add_label and remove_label answer the messages whose labels changed."""

    def setUp(self):
        super().setUp()
        self.label = MailLabel.objects.create(
            owner=self.account.owner, name="Work", color="blue"
        )

    def _labels(self, message):
        return list(message.message_labels.values_list("label__name", flat=True))

    def test_labelling_costs_the_same_whatever_the_number_of_messages(self):
        data = {"label": str(self.label.uuid)}
        many = self.messages + [
            MailMessage.objects.create(
                account=self.account, folder=self.inbox, imap_uid=uid
            )
            for uid in range(10, 30)
        ]
        # Fills the per-user caches, which a cold request reads.
        _batch(self.client, "remove_label", self.messages, data)
        queries = {}
        for size, messages in (("few", self.messages), ("many", many)):
            for action in ("add_label", "remove_label"):
                with CaptureQueriesContext(connection) as captured:
                    resp = _batch(self.client, action, messages, data)
                self.assertEqual(len(resp.data), len(messages))
                queries[size, action] = len(captured)

        for action in ("add_label", "remove_label"):
            self.assertEqual(queries["many", action], queries["few", action], action)

    def test_add_label_attaches_it_and_answers_the_messages(self):
        resp = _batch(
            self.client, "add_label", self.messages, {"label": str(self.label.uuid)}
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(len(resp.data), 2)
        for row in resp.data:
            self.assertEqual(
                row["labels"],
                [{"uuid": str(self.label.uuid), "name": "Work", "color": "blue"}],
            )
        self.assertEqual(self._labels(self.messages[0]), ["Work"])
        self.label.refresh_from_db()
        self.assertEqual(self.label.unread_count, 2)

    def test_a_message_that_held_the_label_already_is_left_out(self):
        MailMessageLabel.objects.create(message=self.messages[0], label=self.label)

        resp = _batch(
            self.client, "add_label", self.messages, {"label": str(self.label.uuid)}
        )

        self.assertEqual(
            [row["uuid"] for row in resp.data], [str(self.messages[1].uuid)]
        )
        self.assertEqual(self._labels(self.messages[0]), ["Work"])

    def test_remove_label_takes_it_off_the_messages_that_held_it(self):
        MailMessageLabel.objects.create(message=self.messages[0], label=self.label)

        resp = _batch(
            self.client, "remove_label", self.messages, {"label": str(self.label.uuid)}
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(
            [row["uuid"] for row in resp.data], [str(self.messages[0].uuid)]
        )
        self.assertEqual(resp.data[0]["labels"], [])
        self.assertEqual(self._labels(self.messages[0]), [])

    def _count_fails(self):
        """Counting the label again fails, once its links are written."""
        return patch(
            "workspace.mail.services.bulk_triage.refresh_label_counts",
            side_effect=OperationalError("database is locked"),
        )

    def test_a_label_whose_count_fails_is_put_on_no_message(self):
        with self._count_fails(), self.assertRaises(OperationalError):
            bulk_triage.label_messages(self.messages, self.label, attached=True)

        self.assertFalse(MailMessageLabel.objects.filter(label=self.label).exists())

    def test_a_label_whose_count_fails_is_taken_off_no_message(self):
        for message in self.messages:
            MailMessageLabel.objects.create(message=message, label=self.label)

        with self._count_fails(), self.assertRaises(OperationalError):
            bulk_triage.label_messages(self.messages, self.label, attached=False)

        self.assertEqual(MailMessageLabel.objects.filter(label=self.label).count(), 2)

    def test_a_label_lands_on_the_messages_of_every_account(self):
        second = _account(self.user, "second@example.com")
        second_inbox = MailFolder.objects.create(
            account=second, name="INBOX", folder_type="inbox"
        )
        elsewhere = MailMessage.objects.create(
            account=second, folder=second_inbox, imap_uid=1
        )

        resp = _batch(
            self.client,
            "add_label",
            [self.messages[0], elsewhere],
            {"label": str(self.label.uuid)},
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(
            sorted(row["uuid"] for row in resp.data),
            sorted([str(self.messages[0].uuid), str(elsewhere.uuid)]),
        )
        self.assertEqual(self._labels(elsewhere), ["Work"])

    def test_other_users_label_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="labelother", password="pass")
        _account(other, "other@example.com")
        foreign = MailLabel.objects.create(owner=other, name="Theirs")
        absent = uuid.uuid4()

        for action in ("add_label", "remove_label"):
            hidden = _batch(
                self.client, action, self.messages, {"label": str(foreign.uuid)}
            )
            unknown = _batch(self.client, action, self.messages, {"label": str(absent)})
            self.assertEqual(hidden.status_code, 400)
            self.assertIn("label", hidden.data["data"])
            self.assertEqual(
                (hidden.status_code, hidden.content),
                (
                    unknown.status_code,
                    unknown.content.replace(
                        str(absent).encode(), str(foreign.uuid).encode()
                    ),
                ),
            )
        self.assertEqual(self._labels(self.messages[0]), [])

    def test_missing_label_400(self):
        resp = _batch(self.client, "add_label", self.messages, {})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("label", resp.data["data"])


class BatchActionOnTheServerTests(TwoMessageBatchMixin, TestCase):
    """The batch endpoint, down to the mailbox the flags are written to."""

    def setUp(self):
        super().setUp()
        self.server = self.enterContext(fake_imap())
        for message in self.messages:
            self.server.deliver("INBOX", uid=message.imap_uid)

    def _server_flags(self):
        return [self.server.flags("INBOX", m.imap_uid) for m in self.messages]

    def test_one_store_per_mailbox_whatever_the_selection_size(self):
        archive = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="archive"
        )
        for uid in (1, 2):
            self.server.deliver("Archive", uid=uid)
            self.messages.append(
                MailMessage.objects.create(
                    account=self.account, folder=archive, imap_uid=uid
                )
            )

        resp = self._post("star")

        self.assertEqual(len(resp.data), 4)
        self.assertEqual(
            sorted(self.server.named("add_flags")),
            [("add_flags", [1, 2], [r"\Flagged"])] * 2,
        )
        self.assertEqual(len(self.server.named("select")), 2)
        for mailbox in ("INBOX", "Archive"):
            for uid in (1, 2):
                self.assertEqual(self.server.flags(mailbox, uid), {r"\Flagged"})

    def test_unflagging_removes_the_flag_in_one_store(self):
        for message in self.messages:
            self.server.set_flags("INBOX", message.imap_uid, r"\Seen")

        resp = self._post("mark_unread")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            self.server.named("remove_flags"), [("remove_flags", [1, 2], [r"\Seen"])]
        )
        self.assertEqual(self._server_flags(), [set(), set()])

    def test_the_flags_reach_the_mailbox_over_one_connection(self):
        resp = self._post("mark_read")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._server_flags(), [{r"\Seen"}, {r"\Seen"}])
        (connection,) = self.server.connections
        self.assertTrue(connection.closed)

    def test_a_store_answered_no_keeps_the_flag_here_only(self):
        """Issue #1740: the answer to the STORE was not read, so a flag the
        server refused was taken for written there."""
        type(self.inbox).objects.filter(pk=self.inbox.pk).update(
            remote_state={"highestmodseq": 7}
        )
        self.server.fail("add_flags")

        resp = self._post("star")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])
        self.assertEqual(self._server_flags(), [set(), set()])
        self.assertFalse(
            MailMessage.objects.filter(folder=self.inbox, is_starred=False).exists()
        )
        self.inbox.refresh_from_db()
        self.assertIsNone(self.inbox.remote_state)

    def test_a_refused_flag_makes_the_sync_read_the_folder(self):
        """The rows say read and the mailbox does not, without the mailbox
        having changed: taken for untouched, the folder would be skipped."""
        type(self.inbox).objects.filter(pk=self.inbox.pk).update(
            remote_state={"highestmodseq": 7}
        )
        self.server.fail("add_flags", times=1)

        self._post("mark_read")

        self.inbox.refresh_from_db()
        self.assertIsNone(self.inbox.remote_state)
        self.assertEqual(self.inbox.remote_state_version, 1)

    def test_flags_the_server_took_keep_the_remote_state(self):
        state = {"highestmodseq": 7}
        type(self.inbox).objects.filter(pk=self.inbox.pk).update(remote_state=state)

        self._post("mark_read")

        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.remote_state, state)

    def test_one_mailbox_answering_no_is_the_only_one_read_again(self):
        archive = MailFolder.objects.create(
            account=self.account, name="Archive", folder_type="archive"
        )
        self.server.deliver("Archive", uid=1)
        self.messages.append(
            MailMessage.objects.create(account=self.account, folder=archive, imap_uid=1)
        )
        MailFolder.objects.filter(account=self.account).update(
            remote_state={"highestmodseq": 7}
        )
        self.server.fail("add_flags", times=1)

        resp = self._post("mark_read")

        flagged = {
            mailbox: self.server.flags(mailbox, 1) == {r"\Seen"}
            for mailbox in ("INBOX", "Archive")
        }
        self.assertEqual(sorted(flagged.values()), [False, True])
        # The answer is the messages of the mailbox that took the flag.
        self.assertEqual(
            sorted(row["uuid"] for row in resp.data),
            sorted(
                str(message.uuid)
                for message in self.messages
                if flagged[message.folder.name]
            ),
        )
        kept = {
            folder.name: folder.remote_state is not None
            for folder in MailFolder.objects.filter(account=self.account)
        }
        self.assertEqual(kept, flagged)
        self.assertFalse(MailMessage.objects.filter(is_read=False).exists())
