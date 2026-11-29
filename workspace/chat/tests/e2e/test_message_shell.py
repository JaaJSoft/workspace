"""E2E cover for the <chat-message-group> shell element.

The shell builds the message bubble chrome client-side (message_shell.js),
for both the server-rendered path (message_group.html writes the element
with slotted content) and the optimistic path (messages.js creates it with
the `pending` attribute). Custom-element behaviour is out of reach for the
node:vm unit-test loader - no DOM - so the rendered shell is pinned here:
own/other alignment and colour variants, the reply quote, the attachment
fragments, the pending variant, and compact-mode participation.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import io

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from playwright.sync_api import expect

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase


def _picture(color):
    buffer = io.BytesIO()
    Image.new("RGB", (640, 400), color).save(buffer, format="PNG")
    return buffer.getvalue()


class MessageShellRenderingTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="shell-tester", password="pass12345")
        self.peer = self.create_user(username="shell-peer")

        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.peer)

        self.other_msg = self._message(self.peer, "a message from the peer")
        self.own_msg = self._message(self.user, "an own message")
        self.reply_msg = self._message(
            self.user, "an answer to the peer", reply_to=self.other_msg
        )

    def _message(self, author, body, **kwargs):
        return Message.objects.create(
            conversation=self.conv,
            author=author,
            body=body,
            body_html=render_message_body(body),
            **kwargs,
        )

    def _open_conversation(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat")
        list_root = self.page.locator("#conversation-list")
        expect(list_root.get_by_text("shell-peer")).to_be_visible()
        list_root.get_by_text("shell-peer").click()
        expect(self.page.locator(f"#msg-{self.own_msg.uuid}")).to_be_visible()

    def _classes(self, locator):
        return set((locator.get_attribute("class") or "").split())

    def test_own_and_other_groups_render_alignment_and_colour_variants(self):
        self._open_conversation()

        own_bubble = self.page.locator(f"#msg-{self.own_msg.uuid}")
        own_group = self.page.locator("chat-message-group[own]", has=own_bubble).first
        self.assertIn("msg-group-end", self._classes(own_group))
        self.assertIn("flex-row-reverse", self._classes(own_group))
        self.assertIn("bg-module/15", self._classes(own_bubble))
        expect(own_bubble).to_have_attribute("data-body", "an own message")
        # Your own messages carry no avatar: side and colour already say who.
        expect(own_group.locator("user-avatar")).to_have_count(0)
        # A settled group shows the timestamp footer, not the pending spinner.
        expect(own_group.locator(".loading-dots")).to_have_count(0)

        other_bubble = self.page.locator(f"#msg-{self.other_msg.uuid}")
        other_group = self.page.locator(
            "chat-message-group:not([own])", has=other_bubble
        ).first
        self.assertIn("msg-group-start", self._classes(other_group))
        self.assertNotIn("flex-row-reverse", self._classes(other_group))
        self.assertIn("bg-base-200", self._classes(other_bubble))
        # Only the other side gets the author header.
        expect(other_group.get_by_text("shell-peer", exact=True)).to_be_visible()
        expect(other_group.locator("user-avatar").first).to_be_visible()

    def test_reply_quote_links_to_the_quoted_message(self):
        self._open_conversation()

        quote = self.page.locator(
            f'#msg-{self.reply_msg.uuid} a[href="#msg-{self.other_msg.uuid}"]'
        )
        expect(quote).to_be_visible()
        expect(quote).to_contain_text("shell-peer")
        expect(quote).to_contain_text("a message from the peer")

    def test_attachments_render_media_preview_and_file_chip(self):
        media_msg = self._message(self.user, "with attachments")
        image = MessageAttachment.objects.create(
            message=media_msg,
            file=SimpleUploadedFile("photo.png", b"fakepng", content_type="image/png"),
            original_name="photo.png",
            mime_type="image/png",
            type="png",
            category="image",
            size=7,
        )
        pdf = MessageAttachment.objects.create(
            message=media_msg,
            file=SimpleUploadedFile(
                "doc.pdf", b"%PDF-fake", content_type="application/pdf"
            ),
            original_name="doc.pdf",
            mime_type="application/pdf",
            type="pdf",
            category="document",
            size=123456,
        )
        self._open_conversation()

        bubble = self.page.locator(f"#msg-{media_msg.uuid}")
        # Single image: full preview from the API URL, stamped for the
        # viewer's prev/next navigation.
        img = bubble.locator(
            f'img[src="/api/v1/chat/attachments/{image.uuid}/content"]'
        )
        expect(img).to_be_attached()
        expect(
            bubble.locator(f'[data-attachment-uuid="{image.uuid}"]')
        ).to_be_attached()
        # Generic file: chip with name + human-readable size and the
        # save-to-files affordance.
        chip = bubble.locator(f'[data-attachment-uuid="{pdf.uuid}"]')
        expect(chip).to_be_visible()
        expect(chip).to_contain_text("doc.pdf")
        # formatFileSize(123456) mirrors Django's filesizeformat, non-breaking
        # space included - the expected string carries a literal U+00A0.
        expect(chip).to_contain_text("120.6 KB")
        expect(chip.locator('button[title="Save to Files"]')).to_be_attached()

    def test_pending_variant_renders_spinner_and_reduced_opacity(self):
        self._open_conversation()

        # Drive the real production path deterministically (no network
        # round-trip to race): the mixin method that sendMessage() calls.
        self.page.evaluate(
            """() => {
              const scope = Alpine.$data(document.getElementById('messages-container'));
              scope._injectOptimisticMessage(
                '_e2e_pending', 'optimistic body', {author: 'shell-peer', body: 'quoted text'}, null,
              );
            }"""
        )

        pending = self.page.locator("chat-message-group#_e2e_pending[pending][own]")
        expect(pending).to_be_visible()
        expect(pending).to_contain_text("optimistic body")
        # The pending extras: reduced opacity on the bubble, a spinner in
        # place of the timestamp, and the (non-interactive) reply quote.
        self.assertIn("opacity-70", self._classes(pending.locator(".msg-bubble")))
        expect(pending.locator(".loading-dots")).to_be_visible()
        expect(pending.get_by_text("quoted text")).to_be_visible()
        expect(pending.locator("a")).to_have_count(0)

        self.page.evaluate(
            """() => {
              Alpine.$data(document.getElementById('messages-container'))
                ._removeOptimisticMessage('_e2e_pending');
            }"""
        )
        expect(pending).to_have_count(0)

    def test_sent_message_replaces_the_pending_bubble_with_the_server_shell(self):
        self._open_conversation()

        composer = self.page.locator(".chat-rich-input")
        composer.fill("round trip through the shell")
        composer.press("Enter")

        # After the POST + refresh, the server-rendered shell owns the text:
        # a real bubble (data-body only exists on settled messages) with no
        # pending group left behind.
        settled = self.page.locator(
            '#message-list-items .msg-bubble[data-body="round trip through the shell"]'
        )
        expect(settled).to_be_visible()
        expect(self.page.locator("chat-message-group[pending]")).to_have_count(0)

    def test_a_sent_message_leaves_the_attachments_above_it_drawn(self):
        media_msg = self._message(self.user, "with a picture")
        image = MessageAttachment.objects.create(
            message=media_msg,
            file=SimpleUploadedFile("photo.png", b"fakepng", content_type="image/png"),
            original_name="photo.png",
            mime_type="image/png",
            type="png",
            category="image",
            size=7,
        )
        self._open_conversation()
        preview = self.page.locator(
            f'#msg-{media_msg.uuid} file-preview[uuid="{image.uuid}"]'
        )
        expect(preview).to_have_attribute("state", "ready")

        # The list reloads after a send and every message is drawn again:
        # a preview already on the page must not go back to its spinner,
        # nor ask the server again.
        requests = []
        self.page.on(
            "request",
            lambda r: (
                requests.append(r.url) if "attachment-previews" in r.url else None
            ),
        )
        self.page.evaluate(
            """() => {
              window.__reloaded = [];
              new MutationObserver((records) => {
                for (const r of records) {
                  if (r.target.getAttribute('state') === 'loading') {
                    window.__reloaded.push(r.target.getAttribute('uuid'));
                  }
                }
              }).observe(document.body, {
                subtree: true, attributes: true, attributeFilter: ['state'],
              });
            }"""
        )
        composer = self.page.locator(".chat-rich-input")
        composer.fill("a message under the picture")
        composer.press("Enter")
        expect(
            self.page.locator(
                '#message-list-items .msg-bubble[data-body="a message under the picture"]'
            )
        ).to_be_visible()

        expect(preview).to_have_attribute("state", "ready")
        self.assertEqual(self.page.evaluate("window.__reloaded"), [])
        self.assertEqual(requests, [])

    def test_a_sent_message_keeps_the_conversation_at_its_end(self):
        for color in ((40, 90, 160), (120, 60, 140), (200, 110, 60)):
            msg = self._message(self.user, "a picture")
            MessageAttachment.objects.create(
                message=msg,
                file=SimpleUploadedFile(
                    "photo.png", _picture(color), content_type="image/png"
                ),
                original_name="photo.png",
                mime_type="image/png",
                type="png",
                category="image",
                size=1000,
            )
        # Tall enough that the list, once its pictures lose their size in the
        # swap, fits in the view and the scroll falls to the top.
        self.page.set_viewport_size({"width": 1280, "height": 1100})
        self._open_conversation()
        self.page.wait_for_function(
            """() => Array.from(document.querySelectorAll('#messages-container file-preview img'))
                .filter(i => i.complete && i.naturalWidth).length === 3"""
        )

        # The list is drawn again from the server after a send, its pictures
        # without a size until they load: the view must end on the message
        # just sent, not on the top of the conversation.
        composer = self.page.locator(".chat-rich-input")
        composer.fill("a message under the pictures")
        composer.press("Enter")
        sent = self.page.locator(
            '#message-list-items .msg-bubble[data-body="a message under the pictures"]'
        )
        expect(sent).to_be_visible()
        self.page.wait_for_function(
            """() => Array.from(document.querySelectorAll('#messages-container file-preview img'))
                .filter(i => i.complete && i.naturalWidth).length === 3"""
        )
        self.page.wait_for_timeout(300)
        expect(sent).to_be_in_viewport()

    def test_opening_a_conversation_lands_on_its_last_message(self):
        for color in ((40, 90, 160), (120, 60, 140), (200, 110, 60)):
            msg = self._message(self.user, "a picture")
            MessageAttachment.objects.create(
                message=msg,
                file=SimpleUploadedFile(
                    "photo.png", _picture(color), content_type="image/png"
                ),
                original_name="photo.png",
                mime_type="image/png",
                type="png",
                category="image",
                size=1000,
            )
        last = self._message(self.user, "the last word")

        # The pictures arrive after the list is drawn and push it down: the
        # view must still end on the last message.
        self._open_conversation()
        self.page.wait_for_function(
            """() => Array.from(document.querySelectorAll('#messages-container file-preview img'))
                .filter(i => i.complete && i.naturalWidth).length === 3"""
        )
        self.page.wait_for_timeout(300)
        expect(self.page.locator(f"#msg-{last.uuid}")).to_be_in_viewport()

    def test_scrolling_away_from_the_end_stops_following_it(self):
        self._open_conversation()
        # Opening scrolls to the end once more behind its last requests.
        self.page.wait_for_load_state("networkidle")
        scroller = "Alpine.$data(document.getElementById('messages-container')).$refs.messagesContainer"
        grow = """(height) => {
          const block = document.createElement('div');
          block.style.height = height + 'px';
          document.getElementById('messages-container').append(block);
        }"""
        # A list taller than the view, followed to its end.
        self.page.evaluate(grow, 2000)
        self.page.wait_for_timeout(100)
        self.assertGreater(self.page.evaluate(f"{scroller}.scrollTop"), 0)

        # A scroll up that is no wheel or touch (a key, the pagination
        # anchoring) leaves the end: the next growth must not throw the
        # reader back down.
        self.page.evaluate(f"{scroller}.scrollTop = 0")
        self.page.wait_for_timeout(100)
        self.page.evaluate(grow, 300)
        self.page.wait_for_timeout(200)
        self.assertEqual(self.page.evaluate(f"{scroller}.scrollTop"), 0)

    def test_compact_mode_restyles_the_shell_reactively(self):
        self._open_conversation()

        bubble = self.page.locator(f"#msg-{self.own_msg.uuid}")
        self.assertIn("px-3", self._classes(bubble))

        self.page.evaluate("() => window.updateChatPref('compactMessageView', true)")

        # :class bindings written by the shell flip with the preference -
        # no refetch, no rebuild.
        self.page.wait_for_function(
            f"""() => document.getElementById('msg-{self.own_msg.uuid}')
                  .classList.contains('px-2.5')"""
        )
        self.assertNotIn("px-3", self._classes(bubble))

    def test_a_connecting_group_draws_only_its_own_icons(self):
        # createIcons ignores a `nodes` option and falls back to the whole
        # document: the shell redrew every icon on the page each time a group
        # connected.
        self._open_conversation()
        result = self.page.evaluate(
            """() => {
              const bystander = document.querySelector('svg[data-lucide]');
              const group = document.createElement('chat-message-group');
              group.setAttribute('own', '');
              group.setAttribute('pending', '');
              group.body = 'with a file';
              group.pendingFiles = [new File(['x'], 'notes.txt', { type: 'text/plain' })];
              document.querySelector('chat-message-group').parentElement.appendChild(group);
              return {
                drawn: group.querySelectorAll('svg[data-lucide]').length,
                bystanderKept: document.contains(bystander),
              };
            }"""
        )
        self.assertGreater(result["drawn"], 0)
        self.assertTrue(result["bystanderKept"])
