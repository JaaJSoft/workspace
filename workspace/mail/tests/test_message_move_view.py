"""PATCH /api/v1/mail/messages/<uuid> with a folder: the move of one message,
down to the mailboxes on the server."""

import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.tests.imap_fake import BARE, FULL, fake_imap

User = get_user_model()


def _account(owner, address):
    account = MailAccount(
        owner=owner,
        email=address,
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username=address,
    )
    account.set_password("secret")
    account.save()
    return account


def _folder(account, name, folder_type="other", **fields):
    return MailFolder.objects.create(
        account=account,
        name=name,
        display_name=name,
        folder_type=folder_type,
        **fields,
    )


class MessageMoveTestCase(TestCase):
    capabilities = FULL

    def setUp(self):
        self.user = User.objects.create_user(username="mover", password="pass")
        self.account = _account(self.user, "me@example.com")
        self.inbox = _folder(self.account, "INBOX", "inbox")
        self.projects = _folder(self.account, "Projects")
        self.server = self.enterContext(fake_imap(capabilities=self.capabilities))
        self.server.mailbox("Projects")
        self.server.deliver("INBOX", uid=42, subject="Plan")
        self.msg = MailMessage.objects.create(
            account=self.account, folder=self.inbox, imap_uid=42, subject="Plan"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f"/api/v1/mail/messages/{self.msg.uuid}"

    def _move(self, folder, **more):
        target = str(getattr(folder, "uuid", folder))
        return self.client.patch(self.url, {"folder": target, **more}, format="json")


class MessageMoveViewTests(MessageMoveTestCase):
    def test_moves_the_message_and_answers_it_in_its_new_folder(self):
        resp = self._move(self.projects)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["uuid"], str(self.msg.uuid))
        self.assertEqual(
            resp.data["folder"],
            {
                "uuid": str(self.projects.uuid),
                "name": "Projects",
                "display_name": "Projects",
                "type": "other",
            },
        )
        self.assertEqual(self.server.uids("INBOX"), [])
        self.assertEqual(len(self.server.uids("Projects")), 1)
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.folder_id, self.projects.pk)
        self.assertEqual(self.msg.imap_uid, self.server.uids("Projects")[0])

    def test_the_counters_of_both_folders_follow(self):
        MailFolder.objects.filter(pk=self.inbox.pk).update(
            message_count=1, unread_count=1
        )

        self._move(self.projects)

        self.inbox.refresh_from_db()
        self.projects.refresh_from_db()
        self.assertEqual((self.inbox.message_count, self.inbox.unread_count), (0, 0))
        self.assertEqual(
            (self.projects.message_count, self.projects.unread_count), (1, 1)
        )

    def test_naming_the_folder_it_is_in_sends_nothing(self):
        resp = self._move(self.inbox)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["folder"]["uuid"], str(self.inbox.uuid))
        self.assertEqual(self.server.commands, [])

    def test_a_merged_folder_files_into_the_one_it_is_merged_into(self):
        alias = _folder(self.account, "Projets", alias_of=self.projects)

        resp = self._move(alias)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["folder"]["uuid"], str(self.projects.uuid))

    def test_a_message_of_the_merged_group_is_already_there(self):
        alias = _folder(self.account, "Projets", alias_of=self.projects)
        self.server.mailbox("Projets")
        MailMessage.objects.filter(pk=self.msg.pk).update(folder=alias)

        resp = self._move(self.projects)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["folder"]["uuid"], str(alias.uuid))
        self.assertEqual(self.server.commands, [])

    def test_a_move_and_a_flag_in_one_request(self):
        resp = self._move(self.projects, is_read=True)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["folder"]["uuid"], str(self.projects.uuid))
        self.assertIs(resp.data["is_read"], True)
        (moved,) = self.server.uids("Projects")
        self.assertEqual(self.server.flags("Projects", moved), {r"\Seen"})

    def test_a_server_refusing_the_move_answers_502_and_changes_nothing(self):
        self.server.fail("move")

        resp = self._move(self.projects, is_read=True)

        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.data, {"detail": "Failed to move the message"})
        self.assertEqual(self.server.uids("INBOX"), [42])
        self.assertEqual(self.server.flags("INBOX", 42), set())
        self.msg.refresh_from_db()
        self.assertEqual((self.msg.folder_id, self.msg.imap_uid), (self.inbox.pk, 42))
        self.assertFalse(self.msg.is_read)

    def test_a_refused_move_leaves_the_flags_the_message_had(self):
        MailMessage.objects.filter(pk=self.msg.pk).update(is_starred=True)
        self.server.mailbox("INBOX").messages[42].flags.add(r"\Flagged")
        self.server.fail("move")

        resp = self._move(self.projects, is_read=True, is_starred=True)

        self.assertEqual(resp.status_code, 502)
        self.assertEqual(self.server.flags("INBOX", 42), {r"\Flagged"})
        self.msg.refresh_from_db()
        self.assertEqual((self.msg.is_read, self.msg.is_starred), (False, True))
        self.inbox.refresh_from_db()
        self.assertEqual(self.inbox.unread_count, 1)

    def test_other_users_folder_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="pass")
        foreign = _folder(_account(stranger, "them@example.com"), "Private")
        absent = uuid.uuid4()

        hidden = self._move(foreign)
        unknown = self._move(absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertIn("folder", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.assertEqual(self.server.commands, [])

    def test_a_folder_of_another_own_account_answers_like_an_unknown_one(self):
        elsewhere = _folder(_account(self.user, "work@example.com"), "Work")
        absent = uuid.uuid4()

        hidden = self._move(elsewhere)
        unknown = self._move(absent)

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(elsewhere.uuid).encode()
                ),
            ),
        )
        self.assertEqual(self.server.commands, [])
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.folder_id, self.inbox.pk)

    def test_a_refused_folder_writes_no_flag(self):
        resp = self._move(uuid.uuid4(), is_read=True)

        self.assertEqual(resp.status_code, 400)
        self.msg.refresh_from_db()
        self.assertFalse(self.msg.is_read)

    def test_a_null_folder_400(self):
        resp = self.client.patch(self.url, {"folder": None}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("folder", resp.data)


class MessageMoveWithoutUidplusTests(MessageMoveTestCase):
    """A server that does not say which UID the copy took: the row cannot
    follow the message, and the next sync of the target brings it back."""

    capabilities = BARE

    def test_the_move_answers_the_message_it_retired(self):
        resp = self._move(self.projects)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["uuid"], str(self.msg.uuid))
        self.assertEqual(self.server.uids("INBOX"), [])
        self.assertEqual(len(self.server.uids("Projects")), 1)
        self.msg.refresh_from_db()
        self.assertIsNotNone(self.msg.deleted_at)

    def test_the_copy_carries_the_flags_of_the_same_request(self):
        resp = self._move(self.projects, is_read=True, is_starred=True)

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual((resp.data["is_read"], resp.data["is_starred"]), (True, True))
        (copy,) = self.server.uids("Projects")
        self.assertEqual(self.server.flags("Projects", copy), {r"\Seen", r"\Flagged"})

    def test_the_retired_message_is_gone_from_the_list(self):
        self._move(self.projects)

        resp = self.client.get("/api/v1/mail/messages")

        self.assertEqual(resp.data, [])
