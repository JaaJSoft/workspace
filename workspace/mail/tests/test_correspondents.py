from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.common.task_locks import task_lock
from workspace.mail import tasks as mail_tasks
from workspace.mail.models import (
    MailAccount,
    MailCorrespondent,
    MailFolder,
    MailMessage,
)
from workspace.mail.services.correspondents import (
    correspondent_counts,
    count_correspondents,
    queue_correspondent_count,
)
from workspace.mail.services.imap_sync import sync_folder_messages
from workspace.mail.tests.imap_fake import fake_imap
from workspace.people.message_counts import message_count_registry

User = get_user_model()

URL = "/api/v1/mail/correspondents"


def _account(owner, email):
    return MailAccount.objects.create(
        owner=owner, email=email, imap_host="x", smtp_host="x", username=email
    )


class CorrespondentsMixin:
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="corr", password="pass")
        self.account = _account(self.user, "me@example.com")
        self.inbox = self._folder("INBOX", "inbox")
        self.sent = self._folder("Sent", "sent")

    def tearDown(self):
        cache.clear()

    def _folder(self, name, folder_type, account=None):
        return MailFolder.objects.create(
            account=account or self.account,
            name=name,
            folder_type=folder_type,
        )

    def _message(self, folder, sender=("", ""), to=(), cc=(), bcc=(), **fields):
        uid = MailMessage.objects.filter(folder=folder).count() + 1
        return MailMessage.objects.create(
            account=folder.account,
            folder=folder,
            imap_uid=uid,
            from_email=sender[0],
            from_name=sender[1],
            to_addresses=[{"email": e, "name": n} for e, n in to],
            cc_addresses=[{"email": e, "name": n} for e, n in cc],
            bcc_addresses=[{"email": e, "name": n} for e, n in bcc],
            **fields,
        )

    def _counts(self, account=None):
        return dict(
            MailCorrespondent.objects.filter(
                account=account or self.account
            ).values_list("email", "message_count")
        )


class CountCorrespondentsTests(CorrespondentsMixin, TestCase):
    def test_counts_senders_and_every_kind_of_recipient(self):
        self._message(self.inbox, ("bob@x.com", "Bob"), to=[("me@example.com", "")])
        self._message(
            self.sent,
            ("me@example.com", "Me"),
            to=[("bob@x.com", "Bob")],
            cc=[("carol@x.com", "Carol")],
            bcc=[("dave@x.com", "")],
        )
        count_correspondents(self.account)
        self.assertEqual(
            self._counts(), {"bob@x.com": 2, "carol@x.com": 1, "dave@x.com": 1}
        )

    def test_the_accounts_own_address_is_left_out(self):
        self._message(self.inbox, ("bob@x.com", ""), to=[("ME@example.com", "")])
        count_correspondents(self.account)
        self.assertNotIn("me@example.com", self._counts())

    def test_addresses_are_folded_to_lowercase_and_counted_once_per_message(self):
        self._message(
            self.inbox,
            ("Bob@X.com", "Bob"),
            to=[("bob@x.com", "")],
            cc=[(" BOB@x.com ", "")],
        )
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"bob@x.com": 1})

    def test_a_message_held_by_several_folders_counts_once(self):
        archive = self._folder("Archive", "archive")
        for folder in (self.inbox, archive):
            self._message(folder, ("bob@x.com", ""), message_id="<one@x.com>")
        self._message(self.inbox, ("bob@x.com", ""), message_id="<two@x.com>")
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"bob@x.com": 2})

    def test_a_recipient_only_one_copy_names_still_counts_once(self):
        # Sent to oneself with a Bcc: the delivered copy has lost the Bcc.
        self._message(
            self.inbox,
            ("me@example.com", ""),
            to=[("me@example.com", "")],
            message_id="<self@x.com>",
        )
        self._message(
            self.sent,
            ("me@example.com", ""),
            to=[("me@example.com", "")],
            bcc=[("bob@x.com", "")],
            message_id="<self@x.com>",
        )
        self._message(
            self._folder("Archive", "archive"),
            ("me@example.com", ""),
            to=[("me@example.com", "")],
            bcc=[("bob@x.com", "")],
            message_id="<self@x.com>",
        )
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"bob@x.com": 1})

    def test_messages_without_a_message_id_each_count(self):
        self._message(self.inbox, ("bob@x.com", ""))
        self._message(self.inbox, ("bob@x.com", ""))
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"bob@x.com": 2})

    def test_spam_drafts_and_deleted_messages_are_left_out(self):
        # A draft moved out of Drafts keeps its flag.
        self._message(self._folder("Junk", "spam"), ("spammer@x.com", ""))
        self._message(self._folder("Drafts", "drafts"), to=[("draft@x.com", "")])
        self._message(self.inbox, ("gone@x.com", ""), deleted_at=timezone.now())
        self._message(self._folder("Trash", "trash"), ("binned@x.com", ""))
        self._message(self.inbox, to=[("moved@x.com", "")], is_draft=True)
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"binned@x.com": 1})

    def test_keeps_the_most_frequent_name_and_the_latest_date(self):
        early = datetime(2026, 1, 1, tzinfo=UTC)
        late = datetime(2026, 6, 1, tzinfo=UTC)
        self._message(self.inbox, ("bob@x.com", "Bobby"), date=early)
        self._message(self.inbox, ("bob@x.com", "Bob Martin"), date=late)
        self._message(self.inbox, ("bob@x.com", "Bob Martin"), date=None)
        self._message(self.inbox, ("bob@x.com", ""), date=early)
        count_correspondents(self.account)
        row = MailCorrespondent.objects.get(account=self.account)
        self.assertEqual(row.name, "Bob Martin")
        self.assertEqual(row.last_message_at, late)

    def test_a_recount_replaces_the_previous_one(self):
        message = self._message(self.inbox, ("bob@x.com", ""))
        count_correspondents(self.account)
        message.deleted_at = timezone.now()
        message.save(update_fields=["deleted_at"])
        self._message(self.inbox, ("carol@x.com", ""))
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"carol@x.com": 1})

    def test_counts_one_account_at_a_time(self):
        other = _account(self.user, "me@work.com")
        self._message(self._folder("INBOX", "inbox", other), ("bob@x.com", ""))
        self._message(self.inbox, ("carol@x.com", ""))
        count_correspondents(self.account)
        self.assertEqual(self._counts(), {"carol@x.com": 1})
        self.assertEqual(self._counts(other), {})


class CorrespondentCountsTests(CorrespondentsMixin, TestCase):
    def test_adds_up_the_users_accounts_for_the_addresses_asked(self):
        work = _account(self.user, "me@work.com")
        self._message(self.inbox, ("bob@x.com", ""))
        self._message(self.inbox, ("carol@x.com", ""))
        self._message(self._folder("INBOX", "inbox", work), ("bob@x.com", ""))
        count_correspondents(self.account)
        count_correspondents(work)
        self.assertEqual(
            correspondent_counts(self.user, {"bob@x.com", "nobody@x.com"}),
            {"bob@x.com": 2},
        )

    def test_another_users_accounts_count_nothing(self):
        stranger = User.objects.create_user(username="stranger", password="x")
        theirs = _account(stranger, "them@example.com")
        self._message(self._folder("INBOX", "inbox", theirs), ("bob@x.com", ""))
        count_correspondents(theirs)
        self.assertEqual(correspondent_counts(self.user, {"bob@x.com"}), {})

    def test_mail_counts_for_the_people_module(self):
        self._message(self.inbox, ("bob@x.com", ""))
        count_correspondents(self.account)
        self.assertEqual(
            message_count_registry.counts(self.user, {"bob@x.com"}), {"bob@x.com": 1}
        )


class QueueCorrespondentCountTests(CorrespondentsMixin, TestCase):
    def test_queues_one_recount_however_many_changes_come_in(self):
        with patch.object(
            mail_tasks.count_account_correspondents, "apply_async"
        ) as queued:
            with self.captureOnCommitCallbacks(execute=True):
                queue_correspondent_count(self.account)
                queue_correspondent_count(self.account)
        queued.assert_called_once_with(
            args=[str(self.account.pk)], countdown=queued.call_args.kwargs["countdown"]
        )

    def test_the_task_recounts_the_account(self):
        self._message(self.inbox, ("bob@x.com", ""))
        result = mail_tasks.count_account_correspondents(str(self.account.pk))
        self.assertEqual(result, {"status": "ok", "correspondents": 1})
        self.assertEqual(self._counts(), {"bob@x.com": 1})

    def test_a_recount_waits_for_the_one_already_running(self):
        self._message(self.inbox, ("bob@x.com", ""))
        with (
            task_lock(f"mail:correspondents:counting:{self.account.pk}", 60),
            patch.object(
                mail_tasks.count_account_correspondents, "apply_async"
            ) as queued,
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = mail_tasks.count_account_correspondents(str(self.account.pk))
        self.assertEqual(result, {"status": "queued"})
        self.assertEqual(self._counts(), {})
        queued.assert_called_once()

    def test_the_nightly_pass_queues_active_accounts_and_the_never_counted(self):
        counted, uncounted = (
            _account(self.user, email)
            for email in ("counted@example.com", "uncounted@example.com")
        )
        MailAccount.objects.filter(pk__in=[counted.pk, uncounted.pk]).update(
            is_active=False
        )
        self._message(self._folder("INBOX", "inbox", counted), ("bob@x.com", ""))
        count_correspondents(counted)
        with patch.object(
            mail_tasks.count_account_correspondents, "apply_async"
        ) as queued:
            mail_tasks.count_all_correspondents()
        self.assertCountEqual(
            [call.kwargs["args"] for call in queued.call_args_list],
            [[str(self.account.pk)], [str(uncounted.pk)]],
        )


@patch("workspace.mail.services.correspondents.queue_correspondent_count")
class SyncQueuesRecountTests(CorrespondentsMixin, TestCase):
    def test_messages_arriving_queue_a_recount(self, queue):
        with fake_imap() as server:
            server.deliver(self.inbox.name)
            sync_folder_messages(self.account, self.inbox)
        queue.assert_called_once_with(self.account)

    def test_messages_leaving_queue_a_recount(self, queue):
        with fake_imap() as server:
            uid = server.deliver(self.inbox.name)
            sync_folder_messages(self.account, self.inbox)
            queue.reset_mock()
            server.remove(self.inbox.name, uid)
            sync_folder_messages(self.account, self.inbox)
        queue.assert_called_once_with(self.account)

    def test_nothing_changing_queues_nothing(self, queue):
        with fake_imap() as server:
            uid = server.deliver(self.inbox.name)
            sync_folder_messages(self.account, self.inbox)
            queue.reset_mock()
            server.set_flags(self.inbox.name, uid, "\\Seen")
            sync_folder_messages(self.account, self.inbox)
        queue.assert_not_called()

    def test_spam_arriving_queues_nothing(self, queue):
        junk = self._folder("Junk", "spam")
        with fake_imap() as server:
            server.deliver(junk.name)
            sync_folder_messages(self.account, junk)
        queue.assert_not_called()


@patch("workspace.mail.services.correspondents.queue_correspondent_count")
class DeletionQueuesRecountTests(CorrespondentsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.trash = self._folder("Trash", "trash")

    def _stored(self, server, folder):
        uid = server.deliver(folder.name)
        return MailMessage.objects.create(
            account=self.account, folder=folder, imap_uid=uid, from_email="bob@x.com"
        )

    def test_a_message_deleted_for_good_queues_a_recount(self, queue):
        with fake_imap() as server:
            message = self._stored(server, self.trash)
            response = self.client.delete(f"/api/v1/mail/messages/{message.uuid}")
        self.assertEqual(response.status_code, 204, response.content)
        queue.assert_called_once_with(self.account)

    def test_messages_deleted_for_good_together_queue_a_recount(self, queue):
        with fake_imap() as server:
            messages = [self._stored(server, self.trash) for _ in range(2)]
            response = self.client.post(
                "/api/v1/mail/messages/batch",
                {"action": "delete", "uuids": [str(m.uuid) for m in messages]},
                format="json",
            )
        self.assertEqual(response.status_code, 200, response.content)
        queue.assert_called_with(self.account)

    def test_a_message_moved_to_the_trash_still_counts(self, queue):
        with fake_imap() as server:
            server.mailbox(self.trash.name)
            message = self._stored(server, self.inbox)
            response = self.client.delete(f"/api/v1/mail/messages/{message.uuid}")
        self.assertEqual(response.status_code, 204, response.content)
        queue.assert_not_called()

    def test_a_deleted_folder_queues_a_recount(self, queue):
        folder = self._folder("Clients", "other")
        with fake_imap() as server:
            self._stored(server, folder)
            response = self.client.delete(f"/api/v1/mail/folders/{folder.uuid}")
        self.assertEqual(response.status_code, 204, response.content)
        queue.assert_called_once_with(self.account)


class CorrespondentApiTests(CorrespondentsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.work = _account(self.user, "me@work.com")
        for _ in range(3):
            self._message(self.inbox, ("bob@x.com", "Bob Martin"))
        self._message(self.inbox, ("carol@x.com", "Carol Écrit"))
        self._message(self._folder("INBOX", "inbox", self.work), ("bob@x.com", "Bob"))
        count_correspondents(self.account)
        count_correspondents(self.work)

    def _rows(self, query=""):
        response = self.client.get(f"{URL}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return [
            (r["account"]["email"], r["email"], r["message_count"])
            for r in response.json()
        ]

    def test_lists_the_callers_rows_most_messages_first(self):
        self.assertEqual(
            self._rows(),
            [
                ("me@example.com", "bob@x.com", 3),
                ("me@work.com", "bob@x.com", 1),
                ("me@example.com", "carol@x.com", 1),
            ],
        )

    def test_another_users_rows_are_not_listed(self):
        stranger = User.objects.create_user(username="stranger", password="x")
        theirs = _account(stranger, "them@example.com")
        self._message(self._folder("INBOX", "inbox", theirs), ("dan@x.com", ""))
        count_correspondents(theirs)
        self.assertNotIn("dan@x.com", [row[1] for row in self._rows()])

    def test_filters_by_account_and_text(self):
        self.assertEqual(
            self._rows(f"?account={self.work.uuid}"), [("me@work.com", "bob@x.com", 1)]
        )
        self.assertEqual(self._rows("?q=ecrit"), [("me@example.com", "carol@x.com", 1)])

    def test_orders_by_address(self):
        self.assertEqual(
            [row[1] for row in self._rows("?ordering=-email")],
            ["carol@x.com", "bob@x.com", "bob@x.com"],
        )

    def test_an_unknown_ordering_is_refused(self):
        response = self.client.get(f"{URL}?ordering=name")
        self.assertEqual(response.status_code, 400)
        self.assertIn("ordering", response.json())
