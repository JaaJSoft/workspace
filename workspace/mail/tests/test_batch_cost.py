"""What the batch endpoint costs in SQL, against the size of the selection.

A batch runs the same statements whatever its size, but for what each
message's own move writes: the check that the UID the server gave the copy
is free and the UPDATE re-pointing the row (2), or the one UPDATE retiring
it (1). Each batch runs on an account and a server of its own, every message
labelled and announced by an unread notification, so that the counters and
the notifications have something to settle.
"""

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from workspace.mail.models import MailAccount, MailFolder, MailMessage, MailMessageLabel
from workspace.mail.tests.imap_fake import BARE, FULL, fake_imap
from workspace.notifications.models import Notification

User = get_user_model()

URL = "/api/v1/mail/messages/batch"


def statements_without_savepoints(captured):
    """What a capture ran, savepoints left out: each message's move opens its
    own, which tell nothing about what the batch reads."""
    return [
        query
        for query in captured
        if not query["sql"].startswith(("SAVEPOINT", "RELEASE SAVEPOINT"))
    ]


class BatchCostTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="counter", password="pass")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.runs = 0

    def run_batch(self, count, action, source, folders, capabilities, into, account):
        self.runs += 1
        with fake_imap(capabilities=capabilities) as server:
            owner = MailAccount.objects.create(
                owner=self.user,
                email=f"run{self.runs}@example.com",
                imap_host="imap.example.com",
                smtp_host="smtp.example.com",
                username=f"run{self.runs}@example.com",
                **account,
            )
            by_name = {}
            for name, folder_type in (("INBOX", "inbox"), *folders):
                by_name[name] = MailFolder.objects.create(
                    account=owner, name=name, display_name=name, folder_type=folder_type
                )
                server.mailbox(name)
            label = self.user.mail_labels.first()
            messages = [
                MailMessage.objects.create(
                    account=owner,
                    folder=by_name[source],
                    imap_uid=server.deliver(source),
                )
                for _ in range(count)
            ]
            for message in messages:
                MailMessageLabel.objects.create(message=message, label=label)
                Notification.objects.create(
                    recipient=self.user,
                    origin="mail",
                    icon="mail",
                    title="New message",
                    mail_message=message,
                )
            body = {"action": action, "uuids": [str(m.uuid) for m in messages]}
            if into:
                body["data"] = {"folder": str(by_name[into].uuid)}
            with CaptureQueriesContext(connection) as captured:
                resp = self.client.post(URL, body, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(
            [row["uuid"] for row in resp.data], [str(m.uuid) for m in messages]
        )
        return len(statements_without_savepoints(captured)), messages

    def assertCostPerMessage(
        self,
        per_message,
        action,
        source,
        folders=(),
        capabilities=FULL,
        into=None,
        **account,
    ):
        """The batch of 6 runs `3 * per_message` statements more than the
        batch of 3. Answers the messages of the larger one."""
        run = (action, source, folders, capabilities, into, account)
        # The first request of a session also records the user's presence.
        self.run_batch(1, *run)
        small, _ = self.run_batch(3, *run)
        large, messages = self.run_batch(6, *run)
        self.assertEqual(large - small, 3 * per_message, (small, large))
        return messages

    def assertSettled(self, messages):
        self.assertFalse(
            Notification.objects.filter(
                mail_message__in=messages, read_at__isnull=True
            ).exists()
        )

    def assertUnsettled(self, messages):
        self.assertEqual(
            Notification.objects.filter(
                mail_message__in=messages, read_at__isnull=True
            ).count(),
            len(messages),
        )

    def test_delete_into_trash(self):
        messages = self.assertCostPerMessage(
            2, "delete", "INBOX", folders=[("Trash", "trash")]
        )
        self.assertSettled(messages)

    def test_delete_for_good_from_trash(self):
        messages = self.assertCostPerMessage(
            1, "delete", "Trash", folders=[("Trash", "trash")]
        )
        self.assertSettled(messages)

    def test_archive(self):
        messages = self.assertCostPerMessage(
            2, "archive", "INBOX", folders=[("Archive", "archive")]
        )
        self.assertUnsettled(messages)

    def test_archive_creating_the_archive_folder(self):
        self.assertCostPerMessage(2, "archive", "INBOX")

    def test_archive_into_all_mail(self):
        messages = self.assertCostPerMessage(
            1, "archive", "INBOX", archives_in_all_mail=True
        )
        self.assertSettled(messages)

    def test_archive_on_a_server_that_does_not_say_where_the_copy_went(self):
        messages = self.assertCostPerMessage(
            1, "archive", "INBOX", folders=[("Archive", "archive")], capabilities=BARE
        )
        self.assertSettled(messages)

    def test_report_spam(self):
        self.assertCostPerMessage(2, "spam", "INBOX", folders=[("Junk", "spam")])

    def test_not_spam(self):
        self.assertCostPerMessage(2, "not_spam", "Junk", folders=[("Junk", "spam")])

    def test_move(self):
        messages = self.assertCostPerMessage(
            2, "edit", "INBOX", folders=[("Projects", "other")], into="Projects"
        )
        self.assertUnsettled(messages)

    def test_move_on_a_server_that_does_not_say_where_the_copy_went(self):
        messages = self.assertCostPerMessage(
            1,
            "edit",
            "INBOX",
            folders=[("Projects", "other")],
            capabilities=BARE,
            into="Projects",
        )
        self.assertSettled(messages)
