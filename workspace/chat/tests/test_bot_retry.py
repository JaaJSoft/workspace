from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.ai.models import AITask, BotProfile
from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)

from .stream import told

User = get_user_model()


@patch("workspace.chat.services.bot_replies.trigger_bot_response")
class BotRetryTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bot = User.objects.create_user(username="bot")
        BotProfile.objects.create(user=self.bot)
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.alice
        )
        self.alice_member = ConversationMember.objects.create(
            conversation=self.conv, user=self.alice
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.bot)
        Message.objects.create(
            conversation=self.conv,
            author=self.alice,
            body="hello",
        )
        self.failed = Message.objects.create(
            conversation=self.conv, author=self.bot, body="Something went wrong"
        )
        self.client.force_authenticate(self.alice)

    def retry(self, data=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("chat-message-retry", kwargs={"uuid": self.failed.uuid}),
                data,
                format="json",
            )

    def test_the_retried_message_is_gone_and_the_bot_runs_again(self, trigger):
        resp = self.retry()

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.assertFalse(Message.objects.filter(pk=self.failed.pk).exists())
        trigger.assert_called_once()
        self.assertEqual(
            trigger.call_args.kwargs,
            {"replaces": self.failed.uuid, "reasoning_effort": None},
        )

    def test_the_new_answer_reasons_as_long_as_asked(self, trigger):
        resp = self.retry({"reasoning_effort": "high"})

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(trigger.call_args.kwargs["reasoning_effort"], "high")

    def test_an_effort_that_does_not_exist_leaves_the_message(self, trigger):
        resp = self.retry({"reasoning_effort": "maximum"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["reasoning_effort"])
        self.assertTrue(Message.objects.filter(pk=self.failed.pk).exists())
        trigger.assert_not_called()

    def test_with_no_assistant_left_to_answer_the_message_stays(self, trigger):
        ConversationMember.objects.filter(user=self.bot).update(left_at=timezone.now())

        resp = self.retry()

        self.assertEqual(resp.status_code, 409)
        self.assertTrue(Message.objects.filter(pk=self.failed.pk).exists())
        trigger.assert_not_called()

    def test_a_message_that_is_not_the_assistant_s_cannot_be_retried(self, trigger):
        own = Message.objects.get(conversation=self.conv, author=self.alice)

        resp = self.client.post(
            reverse("chat-message-retry", kwargs={"uuid": own.uuid})
        )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertTrue(Message.objects.filter(pk=own.pk).exists())
        trigger.assert_not_called()

    def test_without_a_message_of_the_caller_there_is_nothing_to_answer(self, trigger):
        Message.objects.filter(conversation=self.conv, author=self.alice).delete()

        resp = self.retry()

        self.assertEqual(resp.status_code, 409)
        self.assertTrue(Message.objects.filter(pk=self.failed.pk).exists())
        trigger.assert_not_called()

    def test_a_message_out_of_reach_answers_like_an_unknown_one(self, trigger):
        import uuid

        self.client.force_authenticate(
            User.objects.create_user(username="eve", password="x")
        )

        def answer(message_uuid):
            resp = self.client.post(
                reverse("chat-message-retry", kwargs={"uuid": message_uuid})
            )
            return resp.status_code, resp.content

        self.assertEqual(answer(self.failed.uuid), answer(uuid.uuid4()))
        self.assertEqual(answer(self.failed.uuid)[0], 404)
        self.assertTrue(Message.objects.filter(pk=self.failed.pk).exists())
        trigger.assert_not_called()

    def test_its_attachment_blobs_are_discarded(self, trigger):
        attachment = MessageAttachment.objects.create(
            message=self.failed,
            file=SimpleUploadedFile("out.txt", b"bot output"),
            original_name="out.txt",
            mime_type="text/plain",
            size=10,
        )
        name = attachment.file.name
        self.assertTrue(default_storage.exists(name))

        self.retry()

        self.assertFalse(default_storage.exists(name))

    def test_it_stops_counting_as_unread(self, trigger):
        ConversationMember.objects.filter(pk=self.alice_member.pk).update(
            unread_count=1
        )

        self.retry()

        self.alice_member.refresh_from_db()
        self.assertEqual(self.alice_member.unread_count, 0)

    def test_the_removal_is_told_to_the_people_of_the_conversation(self, trigger):
        """Whoever retried included, for their other pages. A bot reads no stream."""
        cache.clear()
        self.addCleanup(cache.clear)

        self.retry()

        self.assertEqual(
            told(self.alice.pk),
            [
                (
                    "chat.message.deleted",
                    {
                        "uuid": str(self.failed.uuid),
                        "conversation": str(self.conv.uuid),
                        "thread_root": None,
                    },
                )
            ],
        )
        self.assertEqual(told(self.bot.pk), [])


@patch("workspace.ai.tasks.chat.generate_chat_response.delay")
class BotRetryQueueTests(APITestCase):
    """The reply only goes once another one is on its way."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bot = User.objects.create_user(username="bot")
        BotProfile.objects.create(user=self.bot, is_public=True)
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.alice
        )
        for user in (self.alice, self.bot):
            ConversationMember.objects.create(conversation=self.conv, user=user)
        self.asked = Message.objects.create(
            conversation=self.conv, author=self.alice, body="17 times 3?"
        )
        self.reply = Message.objects.create(
            conversation=self.conv, author=self.bot, body="51."
        )
        self.client.force_authenticate(self.alice)

    def retry(self):
        return self.client.post(
            reverse("chat-message-retry", kwargs={"uuid": self.reply.uuid})
        )

    def test_a_request_that_cannot_be_queued_leaves_the_reply(self, delay):
        delay.side_effect = ConnectionError("broker down")

        resp = self.retry()

        self.assertEqual(resp.status_code, 503)
        self.assertEqual(list(resp.data), ["detail"])
        self.assertTrue(
            Message.objects.filter(
                pk=self.reply.pk, body="51.", deleted_at__isnull=True
            ).exists()
        )

    def test_the_run_is_told_which_reply_it_replaces(self, delay):
        self.assertEqual(self.retry().status_code, 204)

        self.assertEqual(
            AITask.objects.get(owner=self.bot).input_data,
            {
                "conversation_id": str(self.conv.pk),
                "message_id": str(self.asked.pk),
                "replaces": str(self.reply.pk),
                "reasoning_effort": "medium",
            },
        )
