"""Tests for the rerender_messages management command.

A message keeps the HTML it was rendered into when it was posted, so a change
to the renderer only reaches earlier messages through this command.
"""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import DIAGRAM_LANGUAGE, render_message_body

User = get_user_model()

STALE = "<p>rendered by an earlier version</p>"
DIAGRAM = f"```{DIAGRAM_LANGUAGE}\nflowchart LR\n  A --> B\n```"


class RerenderMessagesTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username="author", password="pass12345")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, title="Team", created_by=self.author
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.author
        )

    def _message(self, body, **fields):
        return Message.objects.create(
            conversation=self.conversation,
            author=self.author,
            body=body,
            body_html=STALE,
            **fields,
        )

    def _run(self, **options):
        out = StringIO()
        call_command("rerender_messages", stdout=out, **options)
        return out.getvalue()

    def test_a_stored_message_is_rendered_again(self):
        message = self._message("**bold**")

        output = self._run()

        message.refresh_from_db()
        self.assertEqual(message.body_html, render_message_body("**bold**"))
        self.assertIn("Updated: 1/1", output)

    def test_a_dry_run_counts_and_writes_nothing(self):
        message = self._message("**bold**")

        output = self._run(dry_run=True)

        message.refresh_from_db()
        self.assertEqual(message.body_html, STALE)
        self.assertIn("Messages to re-render: 1", output)

    def test_a_deleted_message_is_left_alone(self):
        message = self._message("**bold**", deleted_at=timezone.now())

        self._run()

        message.refresh_from_db()
        self.assertEqual(message.body_html, STALE)

    def test_contains_narrows_the_run_to_the_messages_holding_a_text(self):
        drawn = self._message(DIAGRAM)
        other = self._message("**bold**")

        output = self._run(contains=f"```{DIAGRAM_LANGUAGE}")

        drawn.refresh_from_db()
        other.refresh_from_db()
        # The diagram of a message posted before diagrams were drawn.
        self.assertIn("<mermaid-diagram>", drawn.body_html)
        self.assertEqual(other.body_html, STALE)
        self.assertIn("Updated: 1/1", output)
