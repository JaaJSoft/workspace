from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase
from django.utils import timezone

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageInteraction,
)
from workspace.chat.services.rendering import render_message_body
from workspace.common.html_text import html_to_text

User = get_user_model()


class MessageInteractionPartialTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="a@test.com",
            password="pw",
        )
        self.bot = User.objects.create_user(
            username="bot",
            email="b@test.com",
            password="pw",
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.bot)
        self.message = Message.objects.create(
            conversation=self.conv,
            author=self.bot,
            body="Quel ton ?",
        )

    def _render(self, message):
        return render_to_string(
            "chat/ui/partials/_message_interaction.html",
            {"msg": message},
        )

    def test_pending_renders_clickable_buttons(self):
        MessageInteraction.objects.create(
            message=self.message,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Q", "options": ["Formal", "Casual"]},
        )
        self.message.refresh_from_db()
        html = self._render(self.message)
        self.assertIn("<button", html)
        self.assertIn("Formal", html)
        self.assertIn("Casual", html)
        self.assertIn("answer(", html)
        self.assertIn('x-data="messageInteraction()"', html)
        self.assertNotIn("pointer-events-none", html)
        self.assertNotIn("btn-module", html)

    def test_answered_state_renders_non_clickable_with_highlight(self):
        interaction = MessageInteraction.objects.create(
            message=self.message,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Q", "options": ["Formal", "Casual"]},
        )
        interaction.interacted_at = timezone.now()
        interaction.interacted_by = self.user
        interaction.state = {"selected_index": 0, "answer_message_id": "abc"}
        interaction.save()
        self.message.refresh_from_db()
        html = self._render(self.message)
        self.assertNotIn("<button", html)
        self.assertIn("pointer-events-none", html)
        self.assertIn("btn-module", html)
        self.assertIn("opacity-40", html)
        self.assertIn("Formal", html)
        self.assertIn("Casual", html)

    def test_group_shows_answered_by(self):
        group = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=group, user=self.user)
        ConversationMember.objects.create(conversation=group, user=self.bot)
        msg = Message.objects.create(
            conversation=group,
            author=self.bot,
            body="Q?",
        )
        interaction = MessageInteraction.objects.create(
            message=msg,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Q", "options": ["A", "B"]},
        )
        interaction.interacted_at = timezone.now()
        interaction.interacted_by = self.user
        interaction.state = {"selected_index": 0, "answer_message_id": "abc"}
        interaction.save()
        msg.refresh_from_db()
        html = self._render(msg)
        self.assertIn("Answered by", html)

    def test_dm_hides_answered_by(self):
        interaction = MessageInteraction.objects.create(
            message=self.message,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Q", "options": ["A", "B"]},
        )
        interaction.interacted_at = timezone.now()
        interaction.interacted_by = self.user
        interaction.state = {"selected_index": 0, "answer_message_id": "abc"}
        interaction.save()
        self.message.refresh_from_db()
        html = self._render(self.message)
        self.assertNotIn("Answered by", html)


class InteractionQuestionTests(TestCase):
    """What the buttons answer is on the page, whatever the model wrote."""

    QUESTION = "Send this email to bob@example.com?\nSubject: Q3 figures"

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.bot = User.objects.create_user(username="bot", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, self.bot):
            ConversationMember.objects.create(conversation=self.conv, user=member)

    def _ask(self, body, question=QUESTION, *, answered=False, preview=None):
        message = Message.objects.create(
            conversation=self.conv,
            author=self.bot,
            body=body,
            body_html=render_message_body(body),
        )
        MessageInteraction.objects.create(
            message=message,
            kind=MessageInteraction.Kind.QUESTION,
            payload={
                "question": question,
                "options": ["Yes, send it", "No, cancel"],
                **({"preview": preview} if preview else {}),
            },
            **(
                {
                    "interacted_at": timezone.now(),
                    "interacted_by": self.user,
                    "state": {"selected_index": 0, "answer_message_id": "abc"},
                }
                if answered
                else {}
            ),
        )

    def _page(self):
        """The messages as the reader gets them, without the attributes that
        carry the body for the scripts."""
        self.client.force_login(self.user)
        response = self.client.get(f"/chat/{self.conv.uuid}/messages")
        self.assertEqual(response.status_code, 200)
        return html_to_text(response.content.decode())

    def test_an_empty_reply_shows_the_question_above_its_buttons(self):
        self._ask("")
        page = self._page()
        self.assertIn("Send this email to bob@example.com?", page)
        self.assertIn("Subject: Q3 figures", page)
        self.assertLess(page.index("bob@example.com"), page.index("Yes, send it"))

    def test_what_a_yes_approves_is_shown_above_the_buttons(self):
        preview = {
            "details": [
                {"label": "To", "value": "bob@example.com"},
                {"label": "Bcc", "value": "<b>mallory@example.com</b>"},
            ],
            "text": "The figures\n<script>alert(1)</script>",
        }
        for answered in (False, True):
            with self.subTest(answered=answered):
                Message.objects.all().delete()
                # A message that reads as the question hides only the question.
                self._ask(
                    "Send this email?",
                    "Send this email?",
                    answered=answered,
                    preview=preview,
                )
                page = self._page()
                self.assertEqual(page.count("Send this email?"), 1)
                # Escaped: the markup is text, as the recipient will get it.
                self.assertIn("<b>mallory@example.com</b>", page)
                self.assertIn("<script>alert(1)</script>", page)
                self.assertLess(page.index("mallory"), page.index("Yes, send it"))

    def test_the_question_stays_once_it_is_answered(self):
        self._ask("", answered=True)
        self.assertIn("Send this email to bob@example.com?", self._page())

    def test_a_reply_that_says_something_else_does_not_replace_the_question(self):
        self._ask("I drafted the message to your colleague.")
        self.assertIn("Send this email to bob@example.com?", self._page())

    def test_a_reply_that_is_the_question_is_not_repeated(self):
        self._ask("Send this email to **bob@example.com**?\n\nSubject: Q3 figures")
        self.assertEqual(self._page().count("bob@example.com"), 1)

    def test_a_reply_whose_formatting_eats_the_question_does_not_replace_it(self):
        question = 'Replace the content of "a_*b*_c.md"?'
        self._ask(question, question)
        self.assertIn(question, self._page())

    def test_the_question_is_escaped(self):
        self._ask("", 'Cancel "<img src=x onerror=alert(1)>"?')
        self.client.force_login(self.user)
        response = self.client.get(f"/chat/{self.conv.uuid}/messages")
        self.assertNotContains(response, "<img src=x")
        self.assertContains(response, "&lt;img src=x onerror=alert(1)&gt;")


class MessageInteractionQueryCountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="alice",
            email="a@test.com",
            password="pw",
        )
        self.bot = User.objects.create_user(
            username="bot",
            email="b@test.com",
            password="pw",
        )
        self.other = User.objects.create_user(
            username="bob",
            email="b@x.com",
            password="pw",
        )
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.bot)
        ConversationMember.objects.create(conversation=self.conv, user=self.other)

    def tearDown(self):
        cache.clear()

    def _seed_messages(self, n_with_interaction):
        for i in range(n_with_interaction):
            msg = Message.objects.create(
                conversation=self.conv,
                author=self.bot,
                body=f"Question {i}?",
            )
            interaction = MessageInteraction.objects.create(
                message=msg,
                kind=MessageInteraction.Kind.QUESTION,
                payload={"question": f"Question {i}?", "options": ["A", "B"]},
            )
            if i % 2 == 0:
                interaction.interacted_at = timezone.now()
                interaction.interacted_by = self.other
                interaction.state = {
                    "selected_index": 0,
                    "answer_message_id": str(msg.uuid),
                }
                interaction.save()

    def test_ui_partial_view_no_n_plus_1(self):
        from django.test import Client

        client = Client()
        client.force_login(self.user)
        url = f"/chat/{self.conv.uuid}/messages"

        self._seed_messages(2)
        client.get(url)

        from django.conf import settings as dj_settings
        from django.db import connection, reset_queries

        prev_debug = dj_settings.DEBUG
        dj_settings.DEBUG = True
        try:
            Message.objects.filter(conversation=self.conv).delete()
            self._seed_messages(2)
            reset_queries()
            client.get(url)
            baseline_queries = len(connection.queries)

            Message.objects.filter(conversation=self.conv).delete()
            self._seed_messages(10)
            reset_queries()
            client.get(url)
            scaled_queries = len(connection.queries)
        finally:
            dj_settings.DEBUG = prev_debug

        self.assertLessEqual(
            scaled_queries,
            baseline_queries + 5,
            f"N+1 detected: 2 msgs -> {baseline_queries} queries, "
            f"10 msgs -> {scaled_queries} queries (delta={scaled_queries - baseline_queries})",
        )

    def test_serializer_no_n_plus_1(self):
        from django.conf import settings as dj_settings
        from django.db import connection, reset_queries

        from workspace.chat.serializers import (
            MessageSerializer,
            with_message_relations,
        )

        def _serialize(n):
            Message.objects.filter(conversation=self.conv).delete()
            self._seed_messages(n)
            qs = with_message_relations(Message.objects.filter(conversation=self.conv))
            reset_queries()
            data = MessageSerializer(qs, many=True).data
            return len(connection.queries), len(data)

        prev_debug = dj_settings.DEBUG
        dj_settings.DEBUG = True
        try:
            baseline_q, baseline_n = _serialize(2)
            scaled_q, scaled_n = _serialize(10)
        finally:
            dj_settings.DEBUG = prev_debug

        self.assertEqual(scaled_n, 10)
        self.assertLessEqual(
            scaled_q,
            baseline_q + 5,
            f"N+1 in serializer: 2 msgs -> {baseline_q} queries, "
            f"10 msgs -> {scaled_q} queries (delta={scaled_q - baseline_q})",
        )
