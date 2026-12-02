"""What the message list filters make the database read, on SQLite: a filter
narrowing to a few rows starts from them, never from every message of the
conversation or every attachment of the instance."""

import re
from unittest import skipUnless

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.chat.models import Message, MessageAttachment, PinnedMessage

from .test_chat import ChatTestMixin


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class MessageFilterPlanTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.messages = [
            Message.objects.create(
                conversation=self.group, author=self.creator, body=f"message {i}"
            )
            for i in range(3)
        ]
        PinnedMessage.objects.create(
            conversation=self.group, message=self.messages[0], pinned_by=self.creator
        )
        MessageAttachment.objects.create(
            message=self.messages[1],
            file="chat/photo.png",
            original_name="photo.png",
            mime_type="image/png",
            category="image",
            size=1,
        )
        self.client.force_authenticate(self.member)

    def _plan(self, params):
        """The plan of the list query, one line per step."""
        url = f"/api/v1/chat/conversations/{self.group.uuid}/messages"
        with CaptureQueriesContext(connection) as captured:
            resp = self.client.get(url, params)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        listing = next(
            query["sql"]
            for query in captured.captured_queries
            if ' FROM "chat_message" ' in query["sql"] and " LIMIT " in query["sql"]
        )
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN QUERY PLAN " + listing)
            return [row[-1] for row in cursor.fetchall()]

    def _message_reads(self, plan):
        return [
            line for line in plan if re.match(r"(SEARCH|SCAN) chat_message\b", line)
        ]

    def test_the_unfiltered_list_walks_the_conversation(self):
        # The control: what the pinned list must not do, seen by the same check.
        reads = self._message_reads(self._plan({}))
        self.assertTrue(any("(conversation_id=?)" in line for line in reads), reads)

    def test_the_pinned_list_starts_from_the_conversation_s_pins(self):
        # What the chat asks for each time it opens a conversation.
        plan = self._plan({"pinned": "true", "ordering": "-pinned_at", "limit": 1000})
        self.assertTrue(
            any(
                line.startswith("SEARCH chat_pinnedmessage")
                and "(conversation_id=?)" in line
                for line in plan
            ),
            plan,
        )
        reads = self._message_reads(plan)
        self.assertTrue(reads, plan)
        for line in reads:
            self.assertTrue(line.endswith("(uuid=?)"), plan)

    def test_the_attachment_type_reads_the_attachments_of_the_listed_messages(self):
        for kind in ("image", "media", "file", "image,file"):
            with self.subTest(kind=kind):
                plan = self._plan({"attachment_type": kind})
                # U0 is the attachment table inside the filter's subquery.
                attachment_reads = [
                    line for line in plan if re.match(r"(SEARCH|SCAN) U0\b", line)
                ]
                self.assertTrue(attachment_reads, plan)
                for line in attachment_reads:
                    self.assertTrue(line.startswith("SEARCH U0"), plan)
                    self.assertTrue(line.endswith("(message_id=?)"), plan)
