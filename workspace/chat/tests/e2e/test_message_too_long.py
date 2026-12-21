"""E2E: a message past the length limit can leave as a Markdown file.

Only a rendered page wires the counter row's action to the composer it sits
in: the markdown textarea, the formatted editor, the phone's textarea and the
thread panel's own composer each have to give the body up and send it as an
attachment.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache
from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.users.services.settings import set_setting

MOBILE_VIEWPORT = {"width": 390, "height": 844}
SEND_AS_FILE = "Send as a Markdown file"


class MessageTooLongTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="writer")
        self.peer = self.create_user(username="reader")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.peer)
        self.login_as(self.user)
        self.long_body = "# Build log\n\n" + "x" * settings.CHAT_MESSAGE_MAX_LENGTH

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open_conversation(self):
        self.page.goto(f"{self.live_server_url}/chat/{self.conv.uuid}")
        # The debug toolbar overlays the pane and swallows pointer events.
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _send(self, trigger):
        with self.page.expect_response(
            lambda r: "/messages" in r.url and r.request.method == "POST"
        ):
            trigger()
        return Message.objects.filter(conversation=self.conv).latest("created_at")

    def _assert_sent_as_file(self, message, body, content):
        self.assertEqual(message.body, body)
        attachment = message.attachments.get()
        self.assertEqual(attachment.original_name, "message.md")
        with attachment.file.open("rb") as f:
            self.assertEqual(f.read().decode(), content)

    def test_the_markdown_textarea_hands_the_body_over_as_a_file(self):
        set_setting(self.user, "chat", "preferences", {"composerMode": "markdown"})
        self._open_conversation()
        composer = self.page.locator('textarea[x-ref="messageInput"]')
        composer.fill(self.long_body)
        expect(self.page.get_by_text("13 characters too many")).to_be_visible()
        expect(self.page.get_by_role("button", name="Send message")).to_be_disabled()

        self.page.get_by_role("button", name=SEND_AS_FILE).click()

        expect(self.page.get_by_text("message.md")).to_be_visible()
        expect(composer).to_have_value("")
        expect(composer).to_be_focused()
        expect(self.page.get_by_role("button", name=SEND_AS_FILE)).to_be_hidden()
        composer.type("The log of last night's build")
        message = self._send(lambda: self.page.keyboard.press("Enter"))
        self._assert_sent_as_file(
            message, "The log of last night's build", self.long_body
        )

    def test_the_thread_panel_editor_sends_its_body_as_a_reply_file(self):
        root = Message.objects.create(
            conversation=self.conv,
            author=self.peer,
            body="Can someone share the log?",
            body_html=render_message_body("Can someone share the log?"),
        )
        self.page.goto(
            f"{self.live_server_url}/chat/{self.conv.uuid}?thread={root.uuid}"
        )
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        panel = self.page.locator('[data-testid="thread-composer"]')
        editor = panel.locator(".chat-rich-input")
        expect(editor).to_be_visible()
        # Plain text: the editor writes what it holds as markdown, so a typed
        # "#" would reach the file escaped, as it would reach the message.
        long_text = "y" * (settings.CHAT_MESSAGE_MAX_LENGTH + 1)
        editor.fill(long_text)

        panel.get_by_role("button", name=SEND_AS_FILE).click()

        expect(panel.get_by_text("message.md")).to_be_visible()
        expect(editor).to_have_text("")
        message = self._send(
            lambda: panel.get_by_role("button", name="Send message").click()
        )
        self._assert_sent_as_file(message, "", long_text)
        self.assertEqual(message.thread_root_id, root.uuid)

    def test_a_phone_offers_it_under_its_own_textarea(self):
        self.page.set_viewport_size(MOBILE_VIEWPORT)
        self._open_conversation()
        composer = self.page.locator('textarea[x-ref="messageInputMobile"]')
        composer.fill(self.long_body)

        self.page.get_by_role("button", name=SEND_AS_FILE).click()

        expect(composer).to_have_value("")
        message = self._send(
            lambda: self.page.get_by_role("button", name="Send message").click()
        )
        self._assert_sent_as_file(message, "", self.long_body)

    def test_an_edit_past_the_limit_is_not_offered_a_file(self):
        Message.objects.create(
            conversation=self.conv,
            author=self.user,
            body="short",
            body_html=render_message_body("short"),
        )
        set_setting(self.user, "chat", "preferences", {"composerMode": "markdown"})
        self._open_conversation()
        composer = self.page.locator('textarea[x-ref="messageInput"]')
        expect(composer).to_be_focused()
        self.page.keyboard.press("ArrowUp")
        expect(composer).to_have_value("short")
        # The caret is placed a tick after the text shows: landing inside fill(),
        # it drops the selection and the new text is appended to the old one.
        self.page.evaluate("() => Alpine.nextTick()")
        composer.fill(self.long_body)

        expect(self.page.get_by_text("13 characters too many")).to_be_visible()
        expect(self.page.get_by_role("button", name=SEND_AS_FILE)).to_be_hidden()
