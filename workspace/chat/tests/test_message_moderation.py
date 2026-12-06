"""Who may delete a message: its author, anyone for an assistant's, and an
admin of a group for any message of it - through the API and in the menu."""

import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import BotProfile
from workspace.chat.models import ConversationMember, Message
from workspace.chat.services.deletion import can_delete_message
from workspace.chat.services.posting import post_message

from .test_chat import ChatTestMixin

User = get_user_model()


def _bot(username="helper"):
    bot = User.objects.create_user(username=username, password="x")
    BotProfile.objects.create(user=bot)
    return bot


def _message(conversation, author, body="hello"):
    return Message.objects.select_related("author__bot_profile", "conversation").get(
        pk=post_message(conversation, author, body).pk
    )


class CanDeleteMessageTests(ChatTestMixin, TestCase):
    ADMIN = ConversationMember.Role.ADMIN
    MEMBER = ConversationMember.Role.MEMBER

    def test_the_author_may(self):
        message = _message(self.group, self.member)
        self.assertTrue(can_delete_message(self.member, message, self.MEMBER))

    def test_a_group_admin_may_delete_anyone_s_message(self):
        message = _message(self.group, self.member)
        self.assertTrue(can_delete_message(self.creator, message, self.ADMIN))

    def test_a_member_may_not_delete_someone_else_s(self):
        message = _message(self.group, self.creator)
        self.assertFalse(can_delete_message(self.member, message, self.MEMBER))

    def test_a_direct_message_has_no_admin(self):
        message = _message(self.dm, self.member)
        self.assertFalse(can_delete_message(self.creator, message, self.ADMIN))

    def test_anyone_may_take_down_an_assistant_s_message(self):
        bot = _bot()
        ConversationMember.objects.create(conversation=self.group, user=bot)
        message = _message(self.group, bot)
        self.assertTrue(can_delete_message(self.member, message, self.MEMBER))


@patch("workspace.notifications.tasks.send_push_notification.delay")
class ModerationApiTests(ChatTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _delete_as(self, user, message):
        self.client.force_authenticate(user)
        return self.client.delete(f"/api/v1/chat/messages/{message.uuid}")

    def test_a_group_admin_deletes_a_member_s_message(self, _push):
        message = _message(self.group, self.member)
        resp = self._delete_as(self.creator, message)
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNotNone(Message.objects.get(pk=message.pk).deleted_at)

    def test_a_member_may_not_delete_another_member_s_message(self, _push):
        ConversationMember.objects.create(conversation=self.group, user=self.extra_user)
        message = _message(self.group, self.extra_user)
        resp = self._delete_as(self.member, message)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertIsNone(Message.objects.get(pk=message.pk).deleted_at)

    def test_an_admin_demoted_may_no_longer(self, _push):
        message = _message(self.group, self.member)
        ConversationMember.objects.filter(
            conversation=self.group, user=self.creator
        ).update(role=ConversationMember.Role.MEMBER)
        resp = self._delete_as(self.creator, message)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIsNone(Message.objects.get(pk=message.pk).deleted_at)

    def test_in_a_direct_message_only_the_author_deletes(self, _push):
        message = _message(self.dm, self.member)
        # A role nothing gives in a direct message still grants nothing there.
        ConversationMember.objects.filter(
            conversation=self.dm, user=self.creator
        ).update(role=ConversationMember.Role.ADMIN)
        resp = self._delete_as(self.creator, message)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIsNone(Message.objects.get(pk=message.pk).deleted_at)


class ModerationMenuTests(ChatTestMixin, TestCase):
    """The menu offers Delete on the messages the API lets the viewer delete."""

    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _deletable(self, url):
        html = self.client.get(url).content.decode()
        bubbles = re.findall(r'<div slot="message"[^>]*>', html)
        return {
            re.search(r'data-message-uuid="([^"]+)"', b).group(1): "data-deletable" in b
            for b in bubbles
        }

    def _flow(self, viewer):
        self.client.force_login(viewer)
        return self._deletable(
            reverse(
                "chat_ui:conversation_messages",
                kwargs={"conversation_uuid": self.group.uuid},
            )
        )

    def test_an_admin_sees_delete_on_every_message(self):
        own = _message(self.group, self.creator, "mine")
        theirs = _message(self.group, self.member, "theirs")
        self.assertEqual(
            self._flow(self.creator), {str(own.uuid): True, str(theirs.uuid): True}
        )

    def test_a_member_sees_delete_on_their_own_only(self):
        admins = _message(self.group, self.creator, "admin's")
        own = _message(self.group, self.member, "mine")
        self.assertEqual(
            self._flow(self.member), {str(admins.uuid): False, str(own.uuid): True}
        )

    def test_the_thread_panel_follows_the_same_rule(self):
        root = _message(self.group, self.member, "root")
        reply = Message.objects.get(
            pk=post_message(self.group, self.member, "reply", thread_root=root).pk
        )
        url = reverse("chat_ui:thread_messages", kwargs={"root_uuid": root.uuid})
        for viewer, expected in ((self.creator, True), (self.extra_user, False)):
            if viewer == self.extra_user:
                ConversationMember.objects.create(conversation=self.group, user=viewer)
            with self.subTest(viewer=viewer.username):
                self.client.force_login(viewer)
                self.assertEqual(
                    self._deletable(url),
                    {str(root.uuid): expected, str(reply.uuid): expected},
                )

    def test_a_direct_message_offers_delete_on_one_s_own_only(self):
        ConversationMember.objects.filter(
            conversation=self.dm, user=self.creator
        ).update(role=ConversationMember.Role.ADMIN)
        theirs = _message(self.dm, self.member)
        self.client.force_login(self.creator)
        url = reverse(
            "chat_ui:conversation_messages", kwargs={"conversation_uuid": self.dm.uuid}
        )
        self.assertEqual(self._deletable(url), {str(theirs.uuid): False})
