"""E2E: the open conversation is updated in place, not reloaded.

A new message is drawn after the last group, joining it when it continues
it; a reaction or a read draws its own group again and leaves every other
element of the list as it was. Drives the events the changes really emit
through the same window event the SSE client dispatches.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from playwright.sync_api import expect
from rest_framework.test import APIClient

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.posting import post_message
from workspace.chat.services.rendering import render_message_body
from workspace.chat.sse_provider import SLUG
from workspace.chat.tests.stream import queue_position
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core.sse_registry import read_user_events

ITEMS = "#message-list-items > [data-list-item]"


class MessagesUpdatedInPlaceTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.reader = self.create_user(username="reader", password="pass12345")
        self.writer = self.create_user(username="writer")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.writer
        )
        for member in (self.reader, self.writer):
            ConversationMember.objects.create(
                conversation=self.conversation, user=member
            )
        self.writer_api = APIClient()
        self.writer_api.force_authenticate(self.writer)

    def _post(self, author, body):
        return post_message(
            self.conversation, author, body, body_html=render_message_body(body)
        )

    def _open(self):
        self.login_as(self.reader)
        # Opening the conversation reads it, and the reader is told of their
        # own read too: delivered with what a test does next, it would draw
        # the receipts of their messages again.
        read = f"/api/v1/chat/conversations/{self.conversation.pk}/read"
        with self.page.expect_response(lambda answer: answer.url.endswith(read)):
            self.page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")
        self._cursor = queue_position(self.reader.id)
        expect(self.page.locator(ITEMS).first).to_be_attached()
        # What a reload would replace: every element of the list is marked,
        # and a redraw is an element without the mark.
        self.page.evaluate(
            "(sel) => document.querySelectorAll(sel).forEach((el) => { el.__kept = true; })",
            ITEMS,
        )

    def _deliver(self):
        """Hand the browser what the reader's log holds, as the SSE client does."""
        entries, self._cursor = read_user_events(SLUG, self.reader.id, self._cursor)
        for _position, event in entries:
            self.page.evaluate(
                "([type, data]) => window.dispatchEvent("
                "new CustomEvent('sse:' + type, { detail: data }))",
                [event["type"], event["data"]],
            )

    def _kept(self, message):
        return self.page.locator(f"#msg-{message.pk}").evaluate(
            "(el) => !!el.closest('[data-list-item]').__kept"
        )

    def test_a_message_from_the_same_author_joins_the_last_group(self):
        first = self._post(self.writer, "first of two")
        self._open()

        second = self._post(self.writer, "second of two")
        self._deliver()

        expect(self.page.locator(f"#msg-{second.pk}")).to_be_visible()
        expect(self.page.locator(ITEMS)).to_have_count(1)
        group = self.page.locator(ITEMS).first
        expect(group.locator(f"#msg-{first.pk}")).to_have_count(1)
        expect(group.locator(f"#msg-{second.pk}")).to_have_count(1)

    def test_the_groups_above_the_last_one_stay_as_they_were(self):
        mine = self._post(self.reader, "mine")
        older = self._post(self.writer, "older")
        self._open()

        newer = self._post(self.writer, "newer")
        self._deliver()

        expect(self.page.locator(f"#msg-{newer.pk}")).to_be_visible()
        self.assertTrue(self._kept(mine))
        # The last one is drawn again with the message that joined it.
        self.assertFalse(self._kept(older))
        expect(self.page.locator(ITEMS)).to_have_count(2)

    def test_a_reaction_draws_its_own_message_again_and_nothing_else(self):
        above = self._post(self.writer, "above")
        target = self._post(self.reader, "react to me")
        below = self._post(self.writer, "below")
        self._open()

        response = self.writer_api.put(
            f"/api/v1/chat/messages/{target.pk}/reactions/%F0%9F%91%8D"
        )
        self.assertEqual(response.status_code, 204)
        self._deliver()

        expect(
            self.page.locator(f'[data-reaction-of="{target.pk}"][data-emoji="👍"]')
        ).to_be_visible()
        self.assertFalse(self._kept(target))
        self.assertTrue(self._kept(above))
        self.assertTrue(self._kept(below))
        expect(self.page.locator(ITEMS)).to_have_count(3)

    def test_a_read_draws_the_waiting_receipt_again_and_nothing_else(self):
        above = self._post(self.writer, "above")
        mine = self._post(self.reader, "read me")
        self._open()
        receipt = self.page.locator(f"#msg-item-{mine.pk} [data-read-pending]")
        expect(receipt).to_have_count(1)

        response = self.writer_api.post(
            f"/api/v1/chat/conversations/{self.conversation.pk}/read"
        )
        self.assertIn(response.status_code, (200, 204))
        self._deliver()

        expect(receipt).to_have_count(0)
        expect(self.page.locator(f"#msg-item-{mine.pk}")).to_be_visible()
        self.assertTrue(self._kept(above))
