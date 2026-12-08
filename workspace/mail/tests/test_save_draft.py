"""store_draft and remove_draft, down to the Drafts mailbox on the server.

The critical invariant: a copy is expunged only once the new one is stored.
Otherwise a network or quota failure mid-save loses every copy.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from imapclient.exceptions import IMAPClientError

from workspace.mail.models import MailAccount, MailFolder
from workspace.mail.services.imap_messages import (
    DELETED,
    DRAFT,
    SEEN,
    CopiesLeft,
    remove_draft,
    store_draft,
)
from workspace.mail.tests.imap_fake import BARE, fake_imap, raw_message

User = get_user_model()

OURS = "<our-draft-id@example.com>"


def draft_bytes(subject="hi", message_id=OURS):
    return raw_message(subject=subject, message_id=message_id)


class DraftMailboxTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="draftuser", password="pass")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="user@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="user@example.com",
        )
        self.account.set_password("secret")
        self.account.save()
        self.drafts = MailFolder.objects.create(
            account=self.account,
            name="Drafts",
            display_name="Drafts",
            folder_type=MailFolder.FolderType.DRAFTS,
        )

    def _store(self, server, subject="new", replaced_uid=None):
        store_draft(self.account, self.drafts, draft_bytes(subject), OURS, replaced_uid)

    @staticmethod
    def _subjects(server):
        box = server.mailboxes["Drafts"]
        return [
            raw_message_subject(box.messages[uid].raw) for uid in server.uids("Drafts")
        ]


def raw_message_subject(raw):
    for line in raw.decode().split("\r\n"):
        if line.startswith("Subject: "):
            return line.removeprefix("Subject: ")
    return None


class StoreDraftTests(DraftMailboxTestCase):
    def test_the_new_copy_replaces_the_one_before(self):
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("old"))

            self._store(server)

        self.assertEqual(self._subjects(server), ["new"])
        (new,) = server.uids("Drafts")
        self.assertEqual(server.flags("Drafts", new), {DRAFT, SEEN})
        self.assertEqual(
            [command[0] for command in server.named("append", "uid_expunge")],
            ["append", "uid_expunge"],
        )

    def test_copies_an_earlier_save_left_all_go(self):
        """A save that appended and never got to expunge left two copies: the
        next one removes both."""
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("first"))
            server.deliver("Drafts", raw=draft_bytes("second"))

            self._store(server)

        self.assertEqual(self._subjects(server), ["new"])

    def test_a_refused_append_leaves_every_copy(self):
        with fake_imap() as server:
            old = server.deliver("Drafts", raw=draft_bytes("old"))
            server.fail("append")

            with self.assertRaises(IMAPClientError):
                self._store(server)

        self.assertEqual(server.uids("Drafts"), [old])
        self.assertEqual(server.flags("Drafts", old), set())

    def test_a_failure_after_the_append_says_the_copy_is_stored(self):
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("old"))
            server.fail("select")

            with self.assertRaises(CopiesLeft):
                self._store(server)

        self.assertEqual(self._subjects(server), ["old", "new"])

    def test_a_lost_connection_leaves_every_copy(self):
        with fake_imap() as server:
            old = server.deliver("Drafts", raw=draft_bytes("old"))
            server.fail("append", OSError("connection reset"))

            with self.assertRaises(OSError):
                self._store(server)

        self.assertEqual(server.uids("Drafts"), [old])

    def test_other_drafts_stay(self):
        with fake_imap() as server:
            other = server.deliver(
                "Drafts", raw=draft_bytes("other", "<other@example.com>")
            )

            self._store(server)

        self.assertEqual(server.uids("Drafts")[0], other)
        self.assertEqual(self._subjects(server), ["other", "new"])
        self.assertEqual(server.named("add_flags", "expunge", "uid_expunge"), [])

    def test_a_message_id_merely_containing_the_drafts_stays(self):
        """SEARCH HEADER matches a substring: only an exact Message-ID is a
        copy of the draft."""
        with fake_imap() as server:
            lookalike = server.deliver(
                "Drafts", raw=draft_bytes("lookalike", f"<x{OURS}x>")
            )

            self._store(server)

        self.assertEqual(server.uids("Drafts")[0], lookalike)
        self.assertEqual(self._subjects(server), ["lookalike", "new"])

    def test_a_taken_over_draft_goes_by_its_uid(self):
        """Written by another client, it carries another Message-ID."""
        with fake_imap() as server:
            theirs = server.deliver(
                "Drafts", raw=draft_bytes("theirs", "<thunderbird@example.com>")
            )

            self._store(server, replaced_uid=theirs)

        self.assertEqual(self._subjects(server), ["new"])

    def test_the_drafts_another_client_marked_deleted_stay(self):
        """The expunge names the copies: a plain EXPUNGE would also take every
        draft another mail program flagged deleted and kept."""
        with fake_imap() as server:
            marked = server.deliver(
                "Drafts", raw=draft_bytes("marked", "<marked@x>"), flags=[DELETED]
            )
            server.deliver("Drafts", raw=draft_bytes("old"))

            self._store(server)

        self.assertEqual(self._subjects(server), ["marked", "new"])
        self.assertEqual(server.uids("Drafts")[0], marked)

    def test_without_uidplus_the_copy_before_still_goes(self):
        with fake_imap(capabilities=BARE) as server:
            server.deliver("Drafts", raw=draft_bytes("old"))

            self._store(server)

        self.assertEqual(self._subjects(server), ["new"])
        self.assertEqual(len(server.named("expunge")), 1)


class RemoveDraftTests(DraftMailboxTestCase):
    def test_every_copy_goes_and_nothing_else(self):
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("first"))
            server.deliver("Drafts", raw=draft_bytes("second"))
            theirs = server.deliver("Drafts", raw=draft_bytes("theirs", "<t@x>"))
            server.deliver("Drafts", raw=draft_bytes("other", "<other@x>"))

            remove_draft(self.account, self.drafts, OURS, replaced_uid=theirs)

        self.assertEqual(self._subjects(server), ["other"])

    def test_a_message_id_merely_containing_the_drafts_stays(self):
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("lookalike", f"<x{OURS}x>"))

            remove_draft(self.account, self.drafts, OURS)

        self.assertEqual(self._subjects(server), ["lookalike"])

    def test_no_copy_left_expunges_nothing(self):
        with fake_imap() as server:
            server.deliver("Drafts", raw=draft_bytes("other", "<other@x>"))

            remove_draft(self.account, self.drafts, OURS)

        self.assertEqual(server.named("add_flags", "expunge", "uid_expunge"), [])
