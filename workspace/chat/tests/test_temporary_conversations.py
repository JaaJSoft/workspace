"""A question asked in passing: its conversation stays out of Chat until its
person opens it, and is deleted if they never do."""

import uuid
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.ai.models import AgentGoal, BotProfile
from workspace.chat.models import (
    Conversation,
    Message,
    MessageAttachment,
    PinnedConversation,
)
from workspace.chat.search import search_chat_messages, search_conversations
from workspace.chat.services.conversations import (
    get_unread_counts,
    start_conversation,
)
from workspace.chat.services.message_search import search_messages_qs
from workspace.chat.services.pins import pin_conversation
from workspace.chat.services.posting import post_message
from workspace.chat.services.temporary import RETENTION, keep_conversation
from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.core.sse_registry import read_user_events

User = get_user_model()
URL = "/api/v1/chat/conversations"
TITLE_TASK = "workspace.ai.tasks.chat.generate_conversation_title.delay"
PURGE = "workspace.chat.management.commands.purge_orphan_attachments"


class TemporaryConversationMixin:
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="carol", password="pw")
        self.bot = User.objects.create_user(username="ada", password="pw")
        self.bot.bot_profile = BotProfile.objects.create(user=self.bot, is_public=True)

    def _asked(self, *, answered=True):
        conversation, _ = start_conversation(self.user, [self.bot], is_temporary=True)
        post_message(conversation, self.user, "Which zebra?")
        if answered:
            post_message(conversation, self.bot, "The striped zebra.")
        return conversation

    def _events(self, name):
        events, _position = read_user_events("chat", self.user.pk)
        return [event for _at, event in events if event["type"] == name]


class TemporaryConversationApiTests(TemporaryConversationMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_one_is_started_with_a_bot_and_reached_by_its_uuid(self):
        resp = self.client.post(
            URL, {"members": [self.bot.pk], "is_temporary": True}, format="json"
        )
        self.assertEqual(resp.status_code, 201)
        self.assertIs(resp.data["is_temporary"], True)

        detail = self.client.get(f"{URL}/{resp.data['uuid']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(self.client.get(URL).data, [])

    def test_a_conversation_is_not_temporary_unless_asked(self):
        resp = self.client.post(URL, {"members": [self.bot.pk]}, format="json")
        self.assertIs(resp.data["is_temporary"], False)
        self.assertEqual(len(self.client.get(URL).data), 1)

    def test_people_have_no_temporary_conversation(self):
        for members in ([self.other.pk], [self.other.pk, self.user.pk]):
            resp = self.client.post(
                URL, {"members": members, "is_temporary": True}, format="json"
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn("is_temporary", resp.data)
        self.assertFalse(Conversation.objects.exists())

    def test_it_is_kept_by_a_patch_and_never_made_temporary_again(self):
        conversation = self._asked()
        url = f"{URL}/{conversation.pk}"
        with patch(TITLE_TASK):
            resp = self.client.patch(url, {"is_temporary": False}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertIs(resp.data["is_temporary"], False)
        self.assertEqual(len(self.client.get(URL).data), 1)

        resp = self.client.patch(url, {"is_temporary": True}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("is_temporary", resp.data)

    def test_someone_else_s_answers_like_one_that_does_not_exist(self):
        conversation = self._asked()
        self.client.force_authenticate(self.other)
        answers = [
            self.client.patch(f"{URL}/{pk}", {"is_temporary": False}, format="json")
            for pk in (conversation.pk, uuid.uuid4())
        ]
        self.assertEqual([a.status_code for a in answers], [404, 404])
        self.assertEqual(answers[0].data, answers[1].data)
        conversation.refresh_from_db()
        self.assertTrue(conversation.is_temporary)

    def test_a_goal_set_in_it_keeps_it(self):
        conversation = self._asked()
        with patch(TITLE_TASK):
            resp = self.client.post(
                f"{URL}/{conversation.pk}/goals", {"goal": "Watch"}, format="json"
            )
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(AgentGoal.objects.exists())
        conversation.refresh_from_db()
        self.assertFalse(conversation.is_temporary)

    def test_a_pin_keeps_it(self):
        """Left out of the list, it would make every new order of the pins
        incomplete, and be purged with its pin."""
        conversation = self._asked()
        with patch(TITLE_TASK):
            resp = self.client.put(f"{URL}/{conversation.pk}/pin")
        self.assertEqual(resp.status_code, 204)
        conversation.refresh_from_db()
        self.assertFalse(conversation.is_temporary)

    def test_one_that_cannot_be_kept_is_not_pinned(self):
        conversation = self._asked()
        with (
            patch(
                "workspace.chat.services.pins.keep_conversation",
                side_effect=RuntimeError,
            ),
            self.assertRaises(RuntimeError),
        ):
            pin_conversation(self.user, conversation.pk)
        self.assertFalse(PinnedConversation.objects.exists())


class TemporaryConversationIsHiddenTests(TemporaryConversationMixin, TestCase):
    def test_the_chat_page_does_not_list_it(self):
        conversation = self._asked()
        self.client.force_login(self.user)
        for url in (
            "/chat",
            "/chat/conversations",
            f"/chat/conversations/items?uuids={conversation.pk}",
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertNotContains(resp, str(conversation.pk))

    def test_the_search_finds_it_only_from_inside(self):
        conversation = self._asked()
        self.assertEqual(search_conversations("ada", self.user, 10), [])
        self.assertEqual(search_chat_messages("zebra", self.user, 10), [])
        inside = search_messages_qs(self.user, "zebra", conversation_id=conversation.pk)
        self.assertEqual(inside.count(), 2)

        with patch(TITLE_TASK):
            keep_conversation(conversation.pk)
        self.assertEqual(len(search_conversations("ada", self.user, 10)), 1)
        self.assertEqual(len(search_chat_messages("zebra", self.user, 10)), 2)

    def test_its_answer_counts_as_unread_once_kept(self):
        conversation = self._asked()
        self.assertEqual(
            get_unread_counts(self.user), {"total": 0, "conversations": {}}
        )
        with patch(TITLE_TASK):
            keep_conversation(conversation.pk)
        self.assertEqual(get_unread_counts(self.user)["total"], 1)


class KeepConversationTests(TemporaryConversationMixin, TestCase):
    def _keep(self, conversation):
        with (
            patch(TITLE_TASK) as title,
            self.captureOnCommitCallbacks(execute=True),
        ):
            keep_conversation(conversation.pk, by=self.user)
        return title

    def test_it_is_announced_and_named_once(self):
        conversation = self._asked()
        self._keep(conversation).assert_called_once_with(str(conversation.pk))
        self._keep(conversation).assert_not_called()

        [event] = self._events("chat.conversation.kept")
        self.assertEqual(event["data"], {"uuid": str(conversation.pk)})

    def test_one_still_waiting_for_its_answer_is_named_by_it(self):
        self._keep(self._asked(answered=False)).assert_not_called()


class PurgeTemporaryConversationsTests(
    TemporaryConversationMixin, IsolatedMediaRootMixin, TestCase
):
    def _aged(self, age, **asked):
        conversation = self._asked(**asked)
        Conversation.objects.filter(pk=conversation.pk).update(
            updated_at=timezone.now() - age
        )
        return conversation

    def test_only_those_nobody_kept_go_after_a_week(self):
        expired = self._aged(RETENTION + timedelta(minutes=1))
        recent = self._aged(RETENTION - timedelta(minutes=1))
        kept = self._asked()
        with patch(TITLE_TASK):
            keep_conversation(kept.pk)
        Conversation.objects.filter(pk=kept.pk).update(
            updated_at=timezone.now() - RETENTION * 2
        )

        call_command("purge_orphan_attachments", stdout=StringIO())

        self.assertEqual(
            set(Conversation.objects.values_list("pk", flat=True)),
            {recent.pk, kept.pk},
        )
        self.assertFalse(Message.objects.filter(conversation_id=expired.pk).exists())

    def test_one_kept_as_the_purge_reaches_it_stays_whole(self):
        conversation = self._aged(RETENTION + timedelta(minutes=1))
        attachment = MessageAttachment(
            message=conversation.messages.first(),
            original_name="pic.png",
            mime_type="image/png",
            size=4,
        )
        attachment.file.save("pic.png", ContentFile(b"\x89PNG"))

        def kept_first(conversation_id):
            with patch(TITLE_TASK):
                keep_conversation(conversation_id)

        with (
            patch(f"{PURGE}.lock_conversation", side_effect=kept_first),
            self.captureOnCommitCallbacks(execute=True),
        ):
            call_command("purge_orphan_attachments", stdout=StringIO())

        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())
        self.assertTrue(default_storage.exists(attachment.file.name))
