"""E2E cover for the "load older messages" pagination.

Only a rendered page can prove the alpine-ajax prepend really works: that an
older page lands ABOVE the messages already on screen in chronological order,
without duplicating them, that the pagination state follows the response, and
that the viewport stays anchored on the message the user was reading.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import time
from datetime import timedelta

from django.utils import timezone
from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase

# The messages endpoint pages by 50; 60 seeded messages leave exactly one
# older page (001-010) behind the first load (011-060).
PAGE_SIZE = 50
SEEDED = 60


class MessagePaginationTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="page-tester", password="pass12345")
        self.peer = self.create_user(username="page-peer")

        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.peer)

        # Explicit, strictly increasing timestamps: the cursor filters on
        # created_at__lt, so a tie between two auto_now_add stamps could
        # silently drop a message from either page.
        base = timezone.now() - timedelta(hours=1)
        for i in range(1, SEEDED + 1):
            msg = Message.objects.create(
                conversation=self.conv,
                author=self.peer,
                body=f"pagination message {i:03d}",
                body_html=render_message_body(f"pagination message {i:03d}"),
            )
            Message.objects.filter(pk=msg.pk).update(
                created_at=base + timedelta(seconds=i)
            )

    def _open_conversation(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat")
        row = self.page.locator("#conversation-list button").first
        expect(row).to_be_visible()
        row.click()
        expect(self.page.locator("#messages-container")).to_be_attached()
        # The debug toolbar overlays the pane and swallows pointer events.
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _bubble_texts(self):
        return self.page.eval_on_selector_all(
            "#message-list-items .msg-bubble[data-body]",
            "els => els.map(el => el.dataset.body)",
        )

    # The pane's scroll container ($refs.messagesContainer). Scrolling it to
    # the top is the trigger both tests use: it is the real user gesture, and
    # clicking the "Load older" button instead would race the very same
    # scroll-triggered load that Playwright's scroll-into-view sets off.
    SCROLLER = "document.querySelector('div[x-ref=\"messagesContainer\"]')"

    def _scroll_to_top(self):
        # Opening a conversation scrolls to the bottom twice: right after the
        # merge, then again behind markAsRead/loadPinnedMessages on a double
        # $nextTick. A single scrollTop = 0 can therefore be a no-op
        # assignment on a still-at-0 container (no scroll event fires,
        # nothing loads) or be undone by the deferred scroll before the
        # handler reads it. Re-assert the top every frame until the older
        # page is actually merged in - deterministic whatever the ordering.
        self.page.wait_for_function(
            f"""() => {{
              const oldest = document.querySelector(
                '#message-list-items .msg-bubble[data-body="pagination message 001"]');
              if (oldest) return true;
              const el = {self.SCROLLER};
              if (el) el.scrollTop = 0;
              return false;
            }}"""
        )

    def test_scrolling_to_the_top_prepends_the_previous_page_in_order(self):
        self._open_conversation()

        flow = self.page.locator("#messages-container")
        expect(flow.get_by_text(f"pagination message {SEEDED:03d}")).to_be_visible()
        expect(flow.get_by_text("pagination message 001")).to_have_count(0)
        button = self.page.get_by_role("button", name="Load older messages")
        expect(button).to_be_visible()

        self._scroll_to_top()

        expect(flow.get_by_text("pagination message 001")).to_be_attached()
        texts = self._bubble_texts()
        self.assertEqual(len(texts), SEEDED, "no message may be dropped or duplicated")
        self.assertEqual(
            texts,
            [f"pagination message {i:03d}" for i in range(1, SEEDED + 1)],
            "the older page must sit above the existing messages, oldest first",
        )

        # Everything is loaded: the pagination state followed the response.
        expect(button).to_be_hidden()

    def test_loading_older_messages_keeps_the_viewport_anchored(self):
        self._open_conversation()
        expect(
            self.page.locator("#messages-container").get_by_text(
                f"pagination message {SEEDED:03d}"
            )
        ).to_be_visible()

        before_height = self.page.evaluate(f"{self.SCROLLER}.scrollHeight")
        self._scroll_to_top()
        expect(
            self.page.locator("#messages-container").get_by_text(
                "pagination message 001"
            )
        ).to_be_attached()

        # The restore sets scrollTop to exactly the height the prepend added,
        # which puts the message the user was reading back at the top of the
        # viewport instead of teleporting them 50 messages up.
        self.page.wait_for_function(
            f"""() => {{
              const el = {self.SCROLLER};
              return Math.abs(el.scrollTop - (el.scrollHeight - {before_height})) < 40;
            }}"""
        )

    def _message_at_top(self):
        return self.page.evaluate(
            f"""() => {{
              const top = {self.SCROLLER}.getBoundingClientRect().top;
              const bubbles = document.querySelectorAll(
                '#message-list-items .msg-bubble[data-body]');
              for (const el of bubbles) {{
                const rect = el.getBoundingClientRect();
                if (rect.bottom > top) return {{ body: el.dataset.body, top: rect.top - top }};
              }}
              return null;
            }}"""
        )

    def test_a_stream_reconnection_keeps_the_older_pages_and_the_message_read(self):
        """The stream script dispatches sse:reconnect on every reopening (at
        least every half hour). Its refresh replaced a list grown upwards
        with the latest page, dropping the older messages being read."""
        self._open_conversation()
        flow = self.page.locator("#messages-container")
        expect(flow.get_by_text(f"pagination message {SEEDED:03d}")).to_be_visible()
        self._scroll_to_top()
        expect(flow.get_by_text("pagination message 001")).to_be_attached()
        # Settle the scroll restore of the prepend before taking the anchor.
        self.page.wait_for_timeout(300)
        before = self._message_at_top()
        self.assertIsNotNone(before)

        with self.page.expect_response(lambda r: "/messages?" in r.url):
            self.page.evaluate("window.dispatchEvent(new CustomEvent('sse:reconnect'))")
        self.page.wait_for_timeout(300)

        self.assertEqual(
            self._bubble_texts(),
            [f"pagination message {i:03d}" for i in range(1, SEEDED + 1)],
            "the older page must survive the refresh",
        )
        after = self._message_at_top()
        self.assertEqual(after["body"], before["body"])
        self.assertLess(abs(after["top"] - before["top"]), 2)

    def test_a_reader_who_went_up_stays_there_when_the_opening_ends(self):
        """Opening a conversation ends with a scroll to its newest message,
        once the read receipt and the pins have answered. On a slow server a
        reader has gone up the conversation by then: that scroll took them
        back down."""
        held = []
        self.page.route("**/messages?pinned=true*", lambda route: held.append(route))
        self._open_conversation()
        flow = self.page.locator("#messages-container")
        expect(flow.get_by_text(f"pagination message {SEEDED:03d}")).to_be_visible()
        deadline = time.monotonic() + 10
        while not held and time.monotonic() < deadline:
            self.page.wait_for_timeout(50)
        self.assertTrue(held, "the opening must be waiting on the pins")

        before_height = self.page.evaluate(f"{self.SCROLLER}.scrollHeight")
        self._scroll_to_top()
        anchored = f"""() => {{
          const el = {self.SCROLLER};
          return Math.abs(el.scrollTop - (el.scrollHeight - {before_height})) < 40;
        }}"""
        self.page.wait_for_function(anchored)

        held[0].continue_()
        # The opening's last step, right after its scroll.
        expect(self.page.locator(".chat-rich-input")).to_be_focused()

        self.assertTrue(
            self.page.evaluate(anchored),
            "the reader must stay on the message they were reading",
        )
