"""/api/v1/mail/drafts: a draft started, saved again and deleted, down to the
Drafts mailbox on the server."""

import email
import email.policy
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail import tasks as mail_tasks
from workspace.mail.models import MailAccount, MailDraft, MailFolder, MailMessage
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

    def tearDown(self):
        cache.clear()

    def _body(self, **body):
        return {
            "account": str(self.account.uuid),
            "to": ["bob@example.com"],
            "subject": "Lunch",
            "body_text": "Tomorrow?",
            **body,
        }

    def _save(self, **body):
        """Start a draft, and run the save it queues as a worker would."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(URL, self._body(**body), format="json")

    def _save_again(self, draft_uuid, method="put", **body):
        with self.captureOnCommitCallbacks(execute=True):
            return getattr(self.client, method)(
                f"{URL}/{draft_uuid}",
                body if method == "patch" else self._body(**body),
                format="json",
            )

    def _stored_draft(self, subject="Stored"):
        """A draft of the Drafts folder, as the sync left it."""
        uid = self.server.deliver(
            "Drafts", subject=subject, message_id=f"<{subject}@example.com>"
        )
        return MailMessage.objects.create(
            account=self.account,
            folder=self.drafts,
            imap_uid=uid,
            message_id=f"<{subject}@example.com>",
            subject=subject,
            is_draft=True,
        )

    def _stored(self):
        """The drafts the server holds, parsed."""
        box = self.server.mailboxes["Drafts"]
        return [
            email.message_from_bytes(message.raw, policy=email.policy.default)
            for _uid, message in sorted(box.messages.items())
        ]


class StartDraftApiTests(DraftApiTestCase):
    def test_answers_before_the_mail_server_is_reached(self):
        with patch.object(mail_tasks.flush_draft, "delay") as queue:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(URL, self._body(), format="json")

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertEqual(self.server.connections, [])
        queue.assert_called_once_with(resp.data["uuid"])
        self.assertEqual(resp.data["status"], "pending")
        self.assertIsNone(resp.data["progress"])
        self.assertIsNone(resp.data["error"])
        self.assertIsNone(resp.data["failure"])
        self.assertIsNone(resp.data["copy"])
        self.assertEqual(resp.data["account"]["uuid"], str(self.account.uuid))

    def test_the_draft_reaches_the_drafts_mailbox(self):
        resp = self._save(cc=["carol@example.com"], bcc=["dave@example.com"])

        (stored,) = self._stored()
        self.assertEqual(stored["Subject"], "Lunch")
        self.assertEqual(stored["To"], "bob@example.com")
        self.assertEqual(stored["Cc"], "carol@example.com")
        self.assertEqual(stored["Bcc"], "dave@example.com")
        read = self.client.get(f"{URL}/{resp.data['uuid']}").json()
        self.assertEqual(read["status"], "completed")
        self.assertEqual(read["progress"], 1.0)
        copy = MailMessage.objects.get(uuid=read["copy"]["uuid"])
        self.assertEqual(copy.folder, self.drafts)
        self.assertEqual(read["copy"]["subject"], "Lunch")

    def test_a_draft_needs_no_recipient(self):
        resp = self._save(to=[])

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertEqual(self._stored()[0]["To"], "")

    def test_replaces_goes_on_with_a_stored_draft(self):
        stored = self._stored_draft()

        resp = self._save(subject="Dinner", replaces=str(stored.uuid))

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertEqual([str(m["Subject"]) for m in self._stored()], ["Dinner"])
        gone = self.client.get(f"/api/v1/mail/messages/{stored.uuid}")
        self.assertEqual(gone.status_code, status.HTTP_404_NOT_FOUND)

    def test_replacing_a_draft_that_is_gone_still_saves(self):
        resp = self._save(replaces=str(uuid.uuid4()))

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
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
        self.assertEqual(hidden.status_code, status.HTTP_202_ACCEPTED)
        self.assertIn(77, self.server.uids("Drafts"))
        foreign.refresh_from_db()
        self.assertIsNone(foreign.deleted_at)

    def test_replaces_naming_a_message_that_is_no_draft_expunges_nothing(self):
        """Its UID is a number of its own folder: in Drafts, that number is
        another draft, and it was that one the save expunged."""
        kept = self._stored_draft("Kept")
        inbox = MailFolder.objects.create(
            account=self.account, name="INBOX", folder_type="inbox"
        )
        received = MailMessage.objects.create(
            account=self.account, folder=inbox, imap_uid=kept.imap_uid
        )

        resp = self._save(subject="New", replaces=str(received.uuid))

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertEqual([str(m["Subject"]) for m in self._stored()], ["Kept", "New"])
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
        self.assertFalse(MailDraft.objects.exists())

    def test_an_attachment_out_of_reach_is_refused_before_anything_is_queued(self):
        resp = self._save(attachments=[str(uuid.uuid4())])

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("attachments", resp.data)
        self.assertFalse(MailDraft.objects.exists())

    def test_a_malformed_recipient_400(self):
        resp = self._save(to=["not an address"])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("to", resp.data)
        self.assertFalse(MailDraft.objects.exists())

    def test_a_server_refusing_the_draft_shows_on_the_draft(self):
        self.server.fail("append")

        resp = self._save()

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        read = self.client.get(f"{URL}/{resp.data['uuid']}").json()
        self.assertEqual(read["status"], "failed")
        self.assertEqual(read["error"], "The mail server refused the draft.")
        self.assertEqual(read["failure"], "refused")
        self.assertFalse(MailMessage.objects.exists())

    def test_an_account_without_a_drafts_folder_answers_409(self):
        self.drafts.delete()

        resp = self._save()

        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(resp.data, {"detail": "The account has no Drafts folder."})
        self.assertFalse(MailDraft.objects.exists())

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        self.assertIn(self._save().status_code, (401, 403))
        self.assertEqual(self._stored(), [])


class TakeOverApiTests(DraftApiTestCase):
    def test_replaces_alone_starts_the_draft_and_saves_nothing(self):
        stored = self._stored_draft()

        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(URL, {"replaces": str(stored.uuid)}, format="json")

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.content)
        self.assertEqual(resp.data["status"], "completed")
        self.assertEqual(resp.data["copy"]["uuid"], str(stored.uuid))
        self.assertEqual(self.server.named("append"), [])

    def test_a_draft_out_of_reach_answers_like_an_unknown_one(self):
        other = User.objects.create_user(username="stranger", password="pass")
        other_account = _account(other, "them@example.com")
        other_drafts = MailFolder.objects.create(
            account=other_account, name="Drafts", folder_type="drafts"
        )
        foreign = MailMessage.objects.create(
            account=other_account, folder=other_drafts, imap_uid=77, is_draft=True
        )
        absent = uuid.uuid4()

        hidden = self.client.post(URL, {"replaces": str(foreign.uuid)}, format="json")
        unknown = self.client.post(URL, {"replaces": str(absent)}, format="json")

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            (hidden.status_code, hidden.content),
            (unknown.status_code, unknown.content),
        )
        self.assertFalse(MailDraft.objects.exists())


class SaveAgainApiTests(DraftApiTestCase):
    def setUp(self):
        super().setUp()
        self.draft = self._save(subject="One").data["uuid"]

    def test_put_replaces_the_copy(self):
        resp = self._save_again(self.draft, subject="Two")

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertEqual(resp.data["uuid"], self.draft)
        self.assertEqual([str(m["Subject"]) for m in self._stored()], ["Two"])

    def test_patch_changes_the_fields_it_names(self):
        resp = self._save_again(self.draft, method="patch", subject="Two")

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        (stored,) = self._stored()
        self.assertEqual(stored["Subject"], "Two")
        self.assertEqual(stored["To"], "bob@example.com")

    def test_supersedes_hands_the_moved_draft_over_once_stored(self):
        other = _account(self.user, "second@example.com")
        MailFolder.objects.create(account=other, name="Drafts", folder_type="drafts")

        resp = self._save(account=str(other.uuid), supersedes=self.draft)

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        gone = self.client.get(f"{URL}/{self.draft}")
        self.assertEqual(gone.status_code, status.HTTP_404_NOT_FOUND)

    def test_supersedes_never_reaches_a_draft_of_another_user(self):
        stranger = User.objects.create_user(username="stranger", password="pass")
        self.client.force_authenticate(stranger)
        theirs = _account(stranger, "them@example.com")
        MailFolder.objects.create(account=theirs, name="Drafts", folder_type="drafts")

        resp = self._save(account=str(theirs.uuid), supersedes=self.draft)

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED, resp.content)
        self.assertFalse(MailDraft.objects.get(uuid=self.draft).discarded)

    def test_patch_on_a_draft_nothing_was_saved_into_answers_409(self):
        stored = self._stored_draft()
        taken = self.client.post(URL, {"replaces": str(stored.uuid)}, format="json")

        resp = self._save_again(taken.data["uuid"], method="patch", subject="Two")

        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)

    def test_a_save_that_failed_is_replaced_by_the_next(self):
        self.server.fail("append", times=1)
        self._save_again(self.draft, subject="Two")

        resp = self._save_again(self.draft, subject="Three")

        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual([str(m["Subject"]) for m in self._stored()], ["Three"])

    def test_the_account_stays_the_one_the_draft_started_on(self):
        other = _account(self.user, "second@example.com")

        resp = self._save_again(self.draft, account=str(other.uuid))

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", resp.data)

    def test_another_users_draft_answers_like_an_unknown_one(self):
        stranger = User.objects.create_user(username="stranger", password="pass")
        self.client.force_authenticate(stranger)

        hidden = self._save_again(self.draft, method="patch", subject="Mine")
        unknown = self._save_again(uuid.uuid4(), method="patch", subject="Mine")

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.assertEqual([str(m["Subject"]) for m in self._stored()], ["One"])


class DeleteDraftApiTests(DraftApiTestCase):
    def setUp(self):
        super().setUp()
        self.draft = self._save().data["uuid"]

    def _delete(self, draft_uuid=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(f"{URL}/{draft_uuid or self.draft}")

    def test_deletes_every_copy_for_good(self):
        copy = MailDraft.objects.get(uuid=self.draft).copy

        resp = self._delete()

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self.server.uids("Drafts"), [])
        copy.refresh_from_db()
        self.assertIsNotNone(copy.deleted_at)

    def test_a_resumed_draft_never_saved_again_is_deleted_through_its_take_over(self):
        stored = self._stored_draft()
        taken = self.client.post(URL, {"replaces": str(stored.uuid)}, format="json")

        self._delete(taken.data["uuid"])

        self.assertNotIn(stored.imap_uid, self.server.uids("Drafts"))
        stored.refresh_from_db()
        self.assertIsNotNone(stored.deleted_at)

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

    def test_the_counter_of_the_drafts_folder_follows(self):
        self.drafts.refresh_from_db()
        self.assertEqual(self.drafts.message_count, 1)

        self._delete()

        self.drafts.refresh_from_db()
        self.assertEqual(self.drafts.message_count, 0)
