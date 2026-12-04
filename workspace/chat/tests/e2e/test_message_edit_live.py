"""E2E: a message edited elsewhere is repainted on an open page.

The event says the message was edited, not what it says now: the page reads
it again. Drives the event the edit really emits through the same window
event the SSE client dispatches.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import re

from playwright.sync_api import expect
from rest_framework.test import APIClient

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.posting import post_message
from workspace.chat.services.rendering import render_message_body
from workspace.chat.sse_provider import SLUG
from workspace.chat.tests.stream import queue_position
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core.sse_registry import read_user_events


class MessageEditedElsewhereTests(PlaywrightTestCase):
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
        self.message = post_message(
            self.conversation,
            self.writer,
            "first wording",
            body_html=render_message_body("first wording"),
        )
        self._cursor = queue_position(self.reader.id)

    def _deliver(self):
        """Hand the browser what the reader's log holds, as the SSE client does."""
        entries, self._cursor = read_user_events(SLUG, self.reader.id, self._cursor)
        for _position, event in entries:
            self.page.evaluate(
                "([type, data]) => window.dispatchEvent("
                "new CustomEvent('sse:' + type, { detail: data }))",
                [event["type"], event["data"]],
            )

    def _edit(self, body):
        writer = APIClient()
        writer.force_authenticate(self.writer)
        response = writer.patch(
            f"/api/v1/chat/messages/{self.message.pk}", {"body": body}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_an_edit_made_elsewhere_shows_without_a_reload(self):
        self.login_as(self.reader)
        self.page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")
        bubble = self.page.locator(f'[data-message-uuid="{self.message.pk}"]')
        expect(bubble).to_contain_text("first wording")

        self._edit("second wording")
        self._deliver()

        expect(bubble).to_contain_text("second wording")
        expect(bubble).to_contain_text("(edited)")
        expect(bubble).to_have_attribute("data-body", "second wording")

    def test_a_copy_rendered_by_the_server_says_when_it_was_edited(self):
        # What a read answered late is compared with, so that it never
        # paints an older wording over this one.
        self._edit("second wording")
        self.login_as(self.reader)
        self.page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")

        bubble = self.page.locator(f'[data-message-uuid="{self.message.pk}"]')
        expect(bubble).to_contain_text("second wording")
        expect(bubble).to_have_attribute(
            "data-edited-at", re.compile(r"^\d{4}-\d{2}-\d{2}T")
        )
        edited_at = bubble.get_attribute("data-edited-at")
        self.assertFalse(
            self.page.evaluate("(value) => Number.isNaN(Date.parse(value))", edited_at)
        )
