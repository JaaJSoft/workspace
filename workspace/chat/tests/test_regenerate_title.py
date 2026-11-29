"""Tests for POST /api/v1/chat/conversations/<uuid>/regenerate-title."""

import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import BotProfile
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.common.task_priority import INTERACTIVE_PRIORITY

User = get_user_model()


class ConversationRegenerateTitleViewTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.other = User.objects.create_user(username="other", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        BotProfile.objects.create(user=self.bot_user, system_prompt="Test bot.")

        self.bot_conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
            title="Old title",
        )
        ConversationMember.objects.create(conversation=self.bot_conv, user=self.user)
        ConversationMember.objects.create(
            conversation=self.bot_conv, user=self.bot_user
        )
        Message.objects.create(
            conversation=self.bot_conv, author=self.user, body="Hello bot"
        )

        self.human_conv = Conversation.objects.create(
            kind=Conversation.Kind.DM,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.human_conv, user=self.user)
        ConversationMember.objects.create(conversation=self.human_conv, user=self.other)
        Message.objects.create(
            conversation=self.human_conv, author=self.user, body="Hi"
        )

    def url(self, conversation):
        return f"/api/v1/chat/conversations/{conversation.uuid}/regenerate-title"

    def test_unauthenticated_returns_403(self):
        resp = self.client.post(self.url(self.bot_conv))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_conversation_the_caller_is_not_in_answers_like_an_unknown_one(self):
        self.client.force_authenticate(self.other)

        def answer(conversation_uuid):
            resp = self.client.post(
                f"/api/v1/chat/conversations/{conversation_uuid}/regenerate-title"
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.bot_conv.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.bot_conv.uuid)[0], status.HTTP_404_NOT_FOUND)

    @patch("workspace.ai.tasks.chat.generate_conversation_title.apply_async")
    def test_a_conversation_without_an_assistant_is_a_conflict(self, mock_apply_async):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url(self.human_conv))
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(list(resp.data), ["detail"])
        mock_apply_async.assert_not_called()

    @patch("workspace.ai.tasks.chat.generate_conversation_title.apply_async")
    def test_a_conversation_without_messages_is_a_conflict(self, mock_apply_async):
        Message.objects.filter(conversation=self.bot_conv).delete()
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url(self.bot_conv))
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(list(resp.data), ["detail"])
        mock_apply_async.assert_not_called()

    @patch("workspace.ai.tasks.chat.generate_conversation_title.apply_async")
    def test_dispatches_forced_title_generation_ahead_of_automatic_titles(
        self, mock_apply_async
    ):
        self.client.force_authenticate(self.user)
        resp = self.client.post(self.url(self.bot_conv))
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp.content, b"")
        mock_apply_async.assert_called_once_with(
            [str(self.bot_conv.uuid)], {"force": True}, priority=INTERACTIVE_PRIORITY
        )
