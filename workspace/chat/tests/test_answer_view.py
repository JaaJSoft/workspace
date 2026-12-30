"""One message drawn out of the chat page, as the chat page draws it."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone

from workspace.ai.models import BotProfile
from workspace.chat.models import MessageAttachment, MessageInteraction
from workspace.chat.services.conversations import start_conversation
from workspace.chat.services.posting import post_message
from workspace.chat.services.rendering import render_message_body

User = get_user_model()
BODY = "**Two** things\n\n```mermaid\nflowchart TD\n  A --> B\n```"


class AnswerViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="carol", password="pw")
        self.bot = User.objects.create_user(username="ada", password="pw")
        self.bot.bot_profile = BotProfile.objects.create(user=self.bot, is_public=True)
        self.conversation, _ = start_conversation(
            self.user, [self.bot], is_temporary=True
        )
        self.answer = post_message(
            self.conversation,
            self.bot,
            BODY,
            body_html=render_message_body(BODY),
            tool_data=[
                {
                    "tool_calls": [
                        {
                            "id": "1",
                            "function": {"name": "list_tasks", "arguments": "{}"},
                        }
                    ],
                    "results": [{"tool_call_id": "1", "content": "none"}],
                }
            ],
        )
        self.client.force_login(self.user)

    def _get(self, message=None, conversation=None):
        return self.client.get(
            f"/chat/{conversation or self.conversation.pk}"
            f"/messages/{message or self.answer.pk}"
        )

    def test_it_holds_what_the_conversation_shows_of_the_message(self):
        MessageAttachment.objects.create(
            message=self.answer,
            file=ContentFile(b"%PDF", name="report.pdf"),
            original_name="report.pdf",
            mime_type="application/pdf",
            size=4,
        )
        flow = self.client.get(f"/chat/{self.conversation.pk}/messages")
        answer = self._get()
        for part in (
            "<strong>Two</strong>",
            "<mermaid-diagram>",
            "<ai-tool-call",
            "report.pdf",
        ):
            self.assertContains(flow, part)
            self.assertContains(answer, part)
        self.assertContains(answer, f'id="answer-{self.answer.pk}"')

    def test_its_question_is_answered_there_and_the_rest_needs_no_chat_page(self):
        MessageInteraction.objects.create(
            message=self.answer,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Which one?", "options": ["First", "Second"]},
        )
        answer = self._get()
        self.assertContains(answer, "Which one?")
        self.assertContains(answer, "messageInteraction({ embedded: true })")
        for call in ("startReply(", "saveAttachmentToFiles("):
            self.assertNotContains(answer, call)

    def test_a_message_out_of_reach_answers_like_one_that_does_not_exist(self):
        elsewhere, _ = start_conversation(self.user, [self.bot])
        missing = self._get(message=uuid4())
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self._get(conversation=elsewhere.pk).status_code, 404)

        self.client.force_login(self.other)
        hidden = self._get()
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(hidden.content, self._get(message=uuid4()).content)

    def test_a_deleted_message_is_gone(self):
        self.answer.deleted_at = timezone.now()
        self.answer.save(update_fields=["deleted_at"])
        self.assertEqual(self._get().status_code, 404)
