"""E2E: however the composer is closed, what was written is kept as a draft,
and a draft the mail server refuses afterwards is reported.

Escape and a click outside close a dialog without any script: the browser
does it by itself unless the page takes over.
"""

from __future__ import annotations

import json

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.mail.models import MailAccount

SUBJECT = "Quarterly report"
DRAFT = "01900000-0000-7000-8000-000000000001"


class ComposeCloseTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        user = self.create_user(username="alice")
        MailAccount.objects.create(
            owner=user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice@example.com",
        )
        self.saved = []
        # Answered here: a real save goes on to the account's mail server.
        self.context.route("**/api/v1/mail/drafts", self._answer_save)
        self.login_as(user)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.goto(f"{self.live_server_url}/mail")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self.page.locator("body").press("c")
        self.dialog = self.page.locator("#mail-compose-dialog")
        expect(self.dialog).to_be_visible()

    def _answer_save(self, route):
        self.saved.append(route.request.post_data_json)
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps({"uuid": DRAFT, "copy": None}),
        )

    def _write_subject(self):
        self.dialog.get_by_placeholder("Subject").fill(SUBJECT)

    def _assert_saved_and_closed(self):
        expect(self.dialog).to_be_hidden()
        self.assertEqual([save["subject"] for save in self.saved], [SUBJECT])

    def test_escape_saves_a_draft(self):
        self._write_subject()

        self.page.keyboard.press("Escape")

        self._assert_saved_and_closed()

    def test_escape_saves_the_address_still_being_typed(self):
        self._write_subject()
        self.dialog.get_by_placeholder("recipient@example.com").press_sequentially(
            "bob@example.com"
        )

        self.page.keyboard.press("Escape")

        self._assert_saved_and_closed()
        self.assertEqual(self.saved[0]["to"], ["bob@example.com"])

    def test_a_click_outside_saves_a_draft(self):
        self._write_subject()

        self.page.mouse.click(20, 450)

        self._assert_saved_and_closed()

    def test_giving_up_on_a_file_keeps_the_composer_open(self):
        self._write_subject()

        self.dialog.locator("input[type=file]").dispatch_event(
            "cancel", {"bubbles": True}
        )
        self.page.evaluate("new Promise(requestAnimationFrame)")

        expect(self.dialog).to_be_visible()
        self.assertEqual(self.saved, [])

    def test_a_draft_refused_after_closing_is_reported_and_offered_again(self):
        self.context.route(
            f"**/api/v1/mail/drafts/{DRAFT}",
            lambda route: route.fulfill(
                json={
                    "uuid": DRAFT,
                    "status": "failed",
                    "failure": "refused",
                    "error": "The mail server refused the draft.",
                }
            ),
        )
        self._write_subject()
        self.page.keyboard.press("Escape")
        self._assert_saved_and_closed()

        self.page.evaluate(
            "uuid => window.dispatchEvent(new CustomEvent("
            "'sse:mail.draft.save_failed', { detail: { uuid } }))",
            DRAFT,
        )

        expect(
            self.page.get_by_text("The mail server refused the draft.")
        ).to_be_visible()
        self.page.locator("body").press("c")
        self.page.get_by_role("button", name="Restore").click()
        expect(self.dialog.get_by_placeholder("Subject")).to_have_value(SUBJECT)
