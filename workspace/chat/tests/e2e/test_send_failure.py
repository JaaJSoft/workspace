"""E2E: what the page shows while a message is on its way, and once it failed.

Only a browser loads a picture from its object URL, and only a rendered page
swaps the composer when another conversation or a thread is opened meanwhile.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import io

from django.core.cache import cache
from PIL import Image
from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase

REASON = "The server says why."
LOADED = "img => img.complete && img.naturalWidth > 0"


def _photo():
    buffer = io.BytesIO()
    Image.new("RGB", (320, 200), "teal").save(buffer, format="PNG")
    return {
        "name": "photo.png",
        "mimeType": "image/png",
        "buffer": buffer.getvalue(),
    }


class SendFailureTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="writer")
        self.peer = self.create_user(username="reader")
        self.first = self._conversation("First team")
        self.second = self._conversation("Second team")
        self.question = Message.objects.create(
            conversation=self.first,
            author=self.peer,
            body="a question",
            body_html=render_message_body("a question"),
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat/{self.first.uuid}")
        # The debug toolbar overlays the pane and swallows pointer events.
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        expect(self.page.locator(f"#msg-{self.question.uuid}")).to_be_visible()
        self.held = []
        self.page.route(
            "**/api/v1/chat/conversations/*/messages",
            lambda route: (
                self.held.append(route)
                if route.request.method == "POST"
                else route.continue_()
            ),
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _conversation(self, title):
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title=title, created_by=self.user
        )
        for user in (self.user, self.peer):
            ConversationMember.objects.create(conversation=conversation, user=user)
        return conversation

    def _send(self, composer, text):
        """Send *text* and leave the request without its answer."""
        composer.fill(text)
        with self.page.expect_request(
            lambda r: r.method == "POST" and r.url.endswith("/messages")
        ):
            composer.press("Enter")
        expect(self.page.locator("chat-message-group[pending]")).to_be_visible()

    def _refuse(self):
        self.held.pop().fulfill(status=400, json={"detail": REASON})
        expect(self.page.get_by_text(REASON)).to_be_visible()

    def test_a_refused_reply_comes_back_whole_and_says_why(self):
        composer = self.page.locator(".chat-rich-input")
        expect(composer).to_be_visible()
        self.page.evaluate(
            """uuid => Alpine.$data(document.getElementById('messages-container'))
              .startReply(uuid, 'reader', 'a question')""",
            str(self.question.uuid),
        )
        self.page.locator('input[type="file"]').first.set_input_files(_photo())
        self._send(composer, "an answer")

        pending = self.page.locator("chat-message-group[pending] img[src^='blob:']")
        self.page.wait_for_function(LOADED, arg=pending.element_handle())

        self._refuse()
        expect(self.page.locator("chat-message-group[pending]")).to_have_count(0)
        expect(composer).to_have_text("an answer")
        expect(self.page.get_by_text("Replying to reader")).to_be_visible()
        thumbnail = self.page.locator("img[src^='blob:']")
        expect(thumbnail).to_be_visible()
        self.page.wait_for_function(LOADED, arg=thumbnail.element_handle())

        # The second attempt is the same message, quote and picture included.
        self.page.unroute_all()
        with self.page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/messages")
        ) as answered:
            composer.press("Enter")
        self.assertEqual(answered.value.status, 201)
        sent = Message.objects.get(body="an answer")
        self.assertEqual(sent.reply_to_id, self.question.uuid)
        self.assertEqual(sent.attachments.get().original_name, "photo.png")

    def test_a_message_that_fails_goes_back_to_its_own_conversation(self):
        composer = self.page.locator(".chat-rich-input")
        expect(composer).to_be_visible()
        self._send(composer, "for the first team")

        listed = self.page.locator("#conversation-list")
        listed.get_by_text("Second team").click()
        self.page.wait_for_url(f"**/chat/{self.second.uuid}")
        expect(composer).to_have_text("")
        composer.fill("for the second team")

        self._refuse()
        expect(composer).to_have_text("for the second team")

        listed.get_by_text("First team").click()
        expect(composer).to_have_text("for the first team")

    def test_a_thread_reply_that_fails_once_closed_waits_in_its_thread(self):
        def open_thread(root):
            self.page.evaluate(
                """root => Alpine.$data(document.getElementById('messages-container'))
                  .openThread(root)""",
                root,
            )

        root = str(self.question.uuid)
        open_thread(root)
        panel = self.page.locator('[x-data^="chatThreadPanel"]')
        composer = panel.locator(".chat-rich-input")
        expect(composer).to_be_visible()
        self._send(composer, "in the thread")
        open_thread(None)
        expect(panel).to_have_count(0)

        self._refuse()
        expect(self.page.locator(".chat-rich-input")).to_have_text("")

        open_thread(root)
        expect(composer).to_have_text("in the thread")
