"""POST /api/v1/mail/drafts and DELETE /api/v1/mail/drafts/<uuid>, down to the
Drafts mailbox on the server."""

import email
import email.policy
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.tests.imap_fake import fake_imap

User = get_user_model()

URL = "/api/v1/mail/drafts"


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


class DraftApiTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="drafter", password="pass")
        self.account = _account(self.user, "me@example.com")
        self.drafts = MailFolder.objects.create(
            account=self.account,
            name="Drafts",
            display_name="Drafts",
            folder_type="drafts",
        )
        self.server = self.enterContext(fake_imap())
        self.server.mailbox("Drafts")
        self.client.force_authenticate(self.user)

    def _save(self, **body):
        return self.client.post(
            URL,
            {
                "account": str(self.account.uuid),
                "to": ["bob@example.com"],
                "subject": "Lunch",
                "body_text": "Tomorrow?",
                **body,
            },
            format="json",
        )

    def _stored(self):
        """The drafts the server holds, parsed."""
        box = self.server.mailboxes["Drafts"]
        return [
            email.message_from_bytes(message.raw, policy=email.policy.default)
            for _uid, message in sorted(box.messages.items())
        ]


class SaveDraftApiTests(DraftApiTestCase):
    def test_answers_the_draft_as_a_message(self):
        resp = self._save()

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        draft = MailMessage.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(draft.folder_id, self.drafts.pk)
        self.assertEqual(resp.data["subject"], "Lunch")
        self.assertEqual(resp.data["folder"]["type"], "drafts")
        self.assertEqual(resp.data["account"]["uuid"], str(self.account.uuid))
        self.assertEqual(
            resp.data["to_addresses"], [{"name": "", "email": "bob@example.com"}]
        )
        self.assertIs(resp.data["is_draft"], True)
        self.assertEqual(
            resp.json(),
            self.client.get(f"/api/v1/mail/messages/{draft.uuid}").json(),
        )

    def test_the_draft_reaches_the_drafts_mailbox(self):
        self._save(cc=["carol@example.com"], bcc=["dave@example.com"])

        (stored,) = self._stored()
        self.assertEqual(stored["Subject"], "Lunch")
        self.assertEqual(stored["To"], "bob@example.com")
        self.assertEqual(stored["Cc"], "carol@example.com")
        self.assertEqual(stored["Bcc"], "dave@example.com")

    def test_a_draft_needs_no_recipient(self):
        resp = self.client.post(
            URL, {"account": str(self.account.uuid), "subject": "Idea"}, format="json"
        )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        self.assertEqual(resp.data["to_addresses"], [])

    def test_replaces_supersedes_the_earlier_draft_under_a_new_uuid(self):
        first = self._save().json()

        second = self._save(subject="Dinner", replaces=first["uuid"])

        self.assertEqual(second.status_code, status.HTTP_201_CREATED, second.content)
        self.assertNotEqual(second.data["uuid"], first["uuid"])
        self.assertEqual([m["Subject"] for m in self._stored()], ["Dinner"])
        gone = self.client.get(f"/api/v1/mail/messages/{first['uuid']}")
        self.assertEqual(gone.status_code, status.HTTP_404_NOT_FOUND)

    def test_replacing_a_draft_that_is_gone_still_saves(self):
        resp = self._save(replaces=str(uuid.uuid4()))

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        self.assertEqual(len(self._stored()), 1)

    def test_replaces_never_reaches_a_draft_of_another_user(self):
        other = User.objects.create_user(username="stranger", password="pass")
        other_account = _account(other, "them@example.com")
        other_drafts = MailFolder.objects.create(
            account=other_account, name="Drafts", folder_type="drafts"
        )
        foreign = MailMessage.objects.create(
            account=other_account, folder=other_drafts, imap_uid=77, is_draft=True
        )
        self.server.deliver("Drafts", uid=77, subject="Theirs")

        hidden = self._save(replaces=str(foreign.uuid))
        unknown = self._save(replaces=str(uuid.uuid4()))

        self.assertEqual(hidden.status_code, unknown.status_code)
        self.assertEqual(hidden.status_code, status.HTTP_201_CREATED)
        self.assertIn(77, self.server.uids("Drafts"))
        foreign.refresh_from_db()
        self.assertIsNone(foreign.deleted_at)

    def test_replaces_naming_a_message_that_is_no_draft_expunges_nothing(self):
        """Its UID is a number of its own folder: in Drafts, that number is
        another draft, and it was that one the save expunged."""
        bystander = self._save(subject="Kept").json()
        kept_uid = MailMessage.objects.get(uuid=bystander["uuid"]).imap_uid
        inbox = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        received = MailMessage.objects.create(
            account=self.account, folder=inbox, imap_uid=kept_uid
        )

        resp = self._save(subject="New", replaces=str(received.uuid))

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        self.assertEqual([m["Subject"] for m in self._stored()], ["Kept", "New"])
        received.refresh_from_db()
        self.assertIsNone(received.deleted_at)

    def test_another_users_account_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="stranger", password="pass")
        foreign = _account(other, "them@example.com")
        absent = uuid.uuid4()

        hidden = self._save(account=str(foreign.uuid))
        unknown = self._save(account=str(absent))

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", hidden.data)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (
                unknown.status_code,
                unknown.content.replace(
                    str(absent).encode(), str(foreign.uuid).encode()
                ),
            ),
        )
        self.assertEqual(self._stored(), [])

    def test_a_malformed_recipient_400(self):
        resp = self._save(to=["not an address"])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("to", resp.data)
        self.assertEqual(self._stored(), [])

    def test_a_server_refusing_the_draft_answers_502(self):
        self.server.fail("append")

        resp = self._save()

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to save draft"})
        self.assertFalse(MailMessage.objects.exists())

    def test_an_account_without_a_drafts_folder_answers_502(self):
        self.drafts.delete()

        resp = self._save()

        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(resp.data, {"detail": "Failed to save draft"})

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        self.assertIn(self._save().status_code, (401, 403))
        self.assertEqual(self._stored(), [])


class DeleteDraftApiTests(DraftApiTestCase):
    def setUp(self):
        super().setUp()
        self.draft = MailMessage.objects.get(uuid=self._save().data["uuid"])

    def _delete(self, draft_uuid=None):
        return self.client.delete(f"{URL}/{draft_uuid or self.draft.uuid}")

    def test_deletes_the_draft_for_good(self):
        resp = self._delete()

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self.server.uids("Drafts"), [])
        self.draft.refresh_from_db()
        self.assertIsNotNone(self.draft.deleted_at)

    def test_deleting_twice_answers_like_an_unknown_draft(self):
        self._delete()

        again = self._delete()
        unknown = self._delete(uuid.uuid4())

        self.assertEqual(again.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (again.status_code, again.content), (unknown.status_code, unknown.content)
        )

    def test_another_users_draft_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="pass")
        self.client.force_authenticate(stranger)

        hidden = self._delete()
        unknown = self._delete(uuid.uuid4())

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual(len(self.server.uids("Drafts")), 1)
        self.draft.refresh_from_db()
        self.assertIsNone(self.draft.deleted_at)

    def test_a_message_that_is_no_draft_answers_like_an_unknown_one(self):
        """It was expunged from its own folder for good, past the Trash."""
        inbox = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        self.server.deliver("INBOX", uid=5, subject="Received")
        received = MailMessage.objects.create(
            account=self.account, folder=inbox, imap_uid=5
        )

        refused = self._delete(received.uuid)
        unknown = self._delete(uuid.uuid4())

        self.assertEqual(refused.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (refused.status_code, refused.content),
            (unknown.status_code, unknown.content),
        )
        self.assertEqual(self.server.uids("INBOX"), [5])
        received.refresh_from_db()
        self.assertIsNone(received.deleted_at)

    def test_the_counter_of_the_drafts_folder_follows(self):
        self.drafts.refresh_from_db()
        self.assertEqual(self.drafts.message_count, 1)

        self._delete()

        self.drafts.refresh_from_db()
        self.assertEqual(self.drafts.message_count, 0)
