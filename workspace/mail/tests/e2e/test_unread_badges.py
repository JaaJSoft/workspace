"""E2E: the unread badges of the sidebar follow the messages.

Down to a mail server: what a badge shows at the end is what the server would
be counted for.
"""

from __future__ import annotations

from django.utils import timezone
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.services.counts import refresh_folder_counts
from workspace.mail.tests.imap_fake import fake_imap

SUBJECTS = ("Quarterly report", "Lunch on Friday", "Invoice 2041")


class UnreadBadgesTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.server = self.enterContext(fake_imap())
        self.user = self.create_user(username="alice")
        account = MailAccount.objects.create(
            owner=self.user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )
        self.inbox, self.clients = (
            MailFolder.objects.create(
                account=account, name=name, display_name=label, folder_type=kind
            )
            for name, label, kind in (
                ("INBOX", "Inbox", "inbox"),
                ("Clients", "Clients", "other"),
            )
        )
        self.server.mailbox("Clients")
        self.messages = [
            MailMessage.objects.create(
                account=account,
                folder=self.inbox,
                imap_uid=self.server.deliver("INBOX", subject=subject),
                subject=subject,
                from_name="Bob Martin",
                from_email="bob@example.com",
                body_text="Hello Alice,\n\nHere it is.\n\nBob",
                date=timezone.now(),
            )
            for subject in SUBJECTS
        ]
        refresh_folder_counts(self.inbox)
        self.login_as(self.user)

    def _goto(self, query):
        self.page.goto(f"{self.live_server_url}/mail{query}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _folder(self, label):
        # By its whole name: "All Inboxes" has a badge of its own.
        return (
            self.page.locator("button")
            .filter(has=self.page.get_by_text(label, exact=True))
            .filter(has=self.page.locator(".badge-module"))
        )

    def _expect_badge(self, label, count):
        badge = self._folder(label).locator(".badge-module")
        if count:
            expect(badge).to_have_text(str(count))
        else:
            expect(badge).to_be_hidden()

    def _row(self, subject):
        return self.page.locator("[draggable='true']", has_text=subject)

    def _flag_answered(self):
        # The badges move before the request is sent. Every action that flags
        # is waited for, or its answer would pass for the next one's.
        return self.page.expect_response("**/api/v1/mail/messages/batch")

    def _expect_unread(self, message, unread):
        flags = self.server.flags("INBOX", message.imap_uid)
        self.assertEqual(r"\Seen" not in flags, unread)

    def test_a_message_opened_from_a_link_is_marked_read(self):
        message = self.messages[0]

        with self._flag_answered():
            self._goto(f"?message={message.uuid}")

        expect(self.page.locator("h2", has_text=message.subject)).to_be_visible()
        self._expect_badge("Inbox", 2)
        self._expect_unread(message, False)

    def test_marking_the_open_message_unread_from_its_row_counts_it_once(self):
        message = self.messages[0]
        self._goto(f"?folder={self.inbox.uuid}")
        with self._flag_answered():
            self._row(message.subject).click()
        self._expect_badge("Inbox", 2)
        toggle = self.page.get_by_role("button", name="Mark unread").first
        expect(toggle).to_be_visible()

        self._row(message.subject).click(button="right")
        menu = self.page.locator("#message-context-menu")
        with self._flag_answered():
            menu.get_by_text("Mark unread").click()

        self._expect_badge("Inbox", 3)
        expect(toggle).to_be_hidden()
        with self._flag_answered():
            self.page.keyboard.press("u")
        self._expect_badge("Inbox", 2)
        self._expect_unread(message, False)

    def test_an_unread_message_dropped_on_a_folder_counts_there(self):
        self._goto(f"?folder={self.inbox.uuid}")
        self._expect_badge("Inbox", 3)

        self.page.evaluate(
            """() => {
                window.__negotiated = {};
                // Bubble phase: the page's own handlers have run by then.
                window.addEventListener('dragstart', (e) => {
                    window.__negotiated.allowed = e.dataTransfer.effectAllowed;
                });
                window.addEventListener('dragover', (e) => {
                    window.__negotiated.asked = e.dataTransfer.dropEffect;
                });
            }"""
        )

        self._row(SUBJECTS[0]).drag_to(self._folder("Clients"))

        # A real browser refuses the drop when the source does not allow what
        # the target asks for, which a synthesized drag lets through.
        negotiated = self.page.evaluate("window.__negotiated")
        self.assertIn(negotiated["allowed"], {"move", "copyMove"})
        self.assertEqual(negotiated["asked"], "move")
        self._expect_badge("Clients", 1)
        self._expect_badge("Inbox", 2)

        # The folders were read again: the open one still counts down.
        self._row(SUBJECTS[1]).click()
        self._expect_badge("Inbox", 1)
