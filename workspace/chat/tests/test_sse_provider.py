"""What a member's chat stream carries: what the services emit, as they emit it."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from workspace.chat import sse_provider
from workspace.chat.models import (
    Conversation,
    ConversationMember,
    LinkPreview,
    Message,
    MessageInteraction,
)
from workspace.chat.services import pins
from workspace.chat.services.posting import post_message
from workspace.chat.services.reactions import set_reaction
from workspace.chat.sse_provider import ChatSSEProvider
from workspace.chat.tasks import fetch_link_previews
from workspace.users.serializers import UserSummarySerializer

from .stream import sent

User = get_user_model()


def _summary(user):
    return dict(UserSummarySerializer(user).data)


class StreamTestCase(TestCase):
    def setUp(self):
        cache.clear()
        patcher = patch("workspace.notifications.tasks.send_push_notification.delay")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cache.clear()

    def _committed(self, action, *args, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return action(*args, **kwargs)

    def _events(self, provider, event_type, cache_value="dirty"):
        return [
            data
            for name, data in sent(provider.poll(cache_value))
            if name == event_type
        ]


class InteractionSSETests(StreamTestCase):
    def setUp(self):
        super().setUp()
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
        ConversationMember.objects.create(
            conversation=self.conv, user=self.user, role=ConversationMember.Role.ADMIN
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.bot)
        ConversationMember.objects.create(conversation=self.conv, user=self.other)
        self.msg = Message.objects.create(
            conversation=self.conv,
            author=self.bot,
            body="Q?",
        )

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def _answer(self, user):
        interaction = MessageInteraction.objects.create(
            message=self.msg,
            kind=MessageInteraction.Kind.QUESTION,
            payload={"question": "Q", "options": ["A", "B"]},
        )
        with (
            patch("workspace.chat.services.bot_replies.trigger_bot_response"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self._client(user).post(
                f"/api/v1/chat/messages/{self.msg.uuid}/answer",
                {"option_index": 0},
                format="json",
            )
        self.assertEqual(response.status_code, 201)
        return interaction, response.json()["uuid"]

    def _rename(self, **changes):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._client(self.user).patch(
                f"/api/v1/chat/conversations/{self.conv.uuid}", changes, format="json"
            )
        self.assertEqual(response.status_code, 200)

    def test_emits_event_when_other_user_answers(self):
        provider = ChatSSEProvider(self.user, last_event_id=None)

        interaction, answer_uuid = self._answer(self.other)

        (answered,) = self._events(provider, "chat.interaction.updated")
        self.assertEqual(answered["uuid"], str(interaction.uuid))
        self.assertEqual(answered["message"], str(self.msg.uuid))
        self.assertEqual(answered["conversation"], str(self.conv.uuid))
        self.assertEqual(
            answered["interaction"]["state"],
            {"selected_index": 0, "answer_message_id": answer_uuid},
        )
        # Idempotence: a second poll should not re-emit
        self.assertEqual(self._events(provider, "chat.interaction.updated"), [])

    def test_whoever_answered_is_told_too(self):
        """Their other pages lock the question as well."""
        provider = ChatSSEProvider(self.user, last_event_id=None)

        interaction, _answer_uuid = self._answer(self.user)

        self.assertEqual(
            [
                data["uuid"]
                for data in self._events(provider, "chat.interaction.updated")
            ],
            [str(interaction.uuid)],
        )

    def test_a_stream_opened_again_resumes_after_the_last_message_it_sent(self):
        provider = ChatSSEProvider(self.user, last_event_id=None)
        self._committed(post_message, self.conv, self.bot, "one")
        ((_event, resume_point),) = [
            (event, resume_point)
            for event, resume_point in provider.poll("dirty")
            if event["type"] == "chat.message.created"
        ]
        # The stream drops here, and the conversation goes on.
        second = self._committed(post_message, self.conv, self.bot, "two")

        reopened = ChatSSEProvider(self.user, last_event_id=resume_point)
        replayed = [
            data["message"]["uuid"]
            for name, data in sent(reopened.get_initial_events())
            if name == "chat.message.created"
        ]

        self.assertEqual(replayed, [str(second.uuid)])
        self.assertEqual(self._events(reopened, "chat.message.created"), [])

    def test_emits_conversation_updated_on_title_change(self):
        provider = ChatSSEProvider(self.user, last_event_id=None)
        self._rename(title="Fresh title")

        self.assertEqual(
            self._events(provider, "chat.conversation.updated"),
            [{"uuid": str(self.conv.uuid), "title": "Fresh title"}],
        )
        # Idempotence: a second poll should not re-emit
        self.assertEqual(self._events(provider, "chat.conversation.updated"), [])

    def test_no_conversation_updated_when_title_unchanged(self):
        provider = ChatSSEProvider(self.user, last_event_id=None)
        self._rename(description="What we talk about")

        self.assertEqual(self._events(provider, "chat.conversation.updated"), [])


class RelayedEventsTests(StreamTestCase):
    """Each change a service makes reaches the stream of the other members."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="bob", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP,
            created_by=self.user,
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.other)
        self.own_message = Message.objects.create(
            conversation=self.conv, author=self.user, body="Mine"
        )
        self.provider = ChatSSEProvider(self.user, last_event_id=None)

    def test_new_message(self):
        message = self._committed(post_message, self.conv, self.other, "One more")

        delivered = self._events(self.provider, "chat.message.created")

        self.assertEqual(
            [(data["uuid"], data["message"]["body"]) for data in delivered],
            [(str(message.uuid), "One more")],
        )

    def test_new_reaction(self):
        self._committed(set_reaction, self.own_message, self.other, "+1")
        # Reacting again changes nothing, and tells nobody.
        self._committed(set_reaction, self.own_message, self.other, "+1")

        self.assertEqual(
            self._events(self.provider, "chat.reaction.added"),
            [
                {
                    "message": str(self.own_message.uuid),
                    "conversation": str(self.conv.uuid),
                    "emoji": "+1",
                    "user": _summary(self.other),
                }
            ],
        )

    def test_new_pin(self):
        self._committed(pins.pin_message, self.own_message, self.other)

        self.assertEqual(
            self._events(self.provider, "chat.message.pinned"),
            [
                {
                    "uuid": str(self.own_message.uuid),
                    "conversation": str(self.conv.uuid),
                    "pinned_by": _summary(self.other),
                }
            ],
        )

    def test_new_link_preview(self):
        LinkPreview.objects.create(url="https://example.com/article", title="Cached")

        self._committed(
            fetch_link_previews,
            str(self.own_message.pk),
            ["https://example.com/article"],
        )

        self.assertEqual(
            self._events(self.provider, "chat.link_preview.created"),
            [{"conversation": str(self.conv.uuid)}],
        )


class UnreadCountsTests(StreamTestCase):
    """The counts are recounted by the stream: nobody emits them."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="bob", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.other)
        self.clock = 1000.0
        patcher = patch.object(
            sse_provider.time, "monotonic", side_effect=lambda: self.clock
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self):
        return self._committed(post_message, self.conv, self.other, "hello")

    def _totals(self, events):
        return [
            data["total"]
            for name, data in sent(events)
            if name == "chat.unread.changed"
        ]

    def test_a_stream_opens_on_the_counts(self):
        self._post()

        events = ChatSSEProvider(self.user, None).get_initial_events()

        ((event, resume_point),) = events
        self.assertEqual(event["type"], "chat.unread.changed")
        self.assertEqual(
            event["data"], {"total": 1, "conversations": {str(self.conv.uuid): 1}}
        )
        self.assertIsNone(event["actor"])
        self.assertIsNone(resume_point)

    def test_a_dirty_wake_up_recounts(self):
        provider = ChatSSEProvider(self.user, None)
        provider.get_initial_events()
        self._post()
        self.clock += sse_provider._UNREAD_INTERVAL

        self.assertEqual(self._totals(provider.poll("dirty")), [1])

    def test_a_clean_wake_up_recounts_nothing(self):
        provider = ChatSSEProvider(self.user, None)
        provider.get_initial_events()
        self._post()
        self.clock += sse_provider._UNREAD_INTERVAL

        with self.assertNumQueries(0):
            events = provider.poll(None)

        self.assertEqual(
            [name for name, _data in sent(events)], ["chat.message.created"]
        )

    def test_a_recount_held_back_by_the_interval_is_owed(self):
        """Or the counts of a burst would stop at its first message."""
        provider = ChatSSEProvider(self.user, None)
        provider.get_initial_events()
        self._post()
        self.clock += sse_provider._UNREAD_INTERVAL
        self.assertEqual(self._totals(provider.poll("dirty")), [1])

        self._post()
        self.assertEqual(self._totals(provider.poll("dirty")), [])
        self.clock += sse_provider._UNREAD_INTERVAL - 1
        self.assertEqual(self._totals(provider.poll(None)), [])
        self.clock += 1
        self.assertEqual(self._totals(provider.poll(None)), [2])
        self.assertEqual(self._totals(provider.poll(None)), [])

    def test_a_recount_that_fails_keeps_the_events_read_with_it(self):
        """The cursor has moved past them: lost here, they are lost for the
        connection. The counts follow once the database answers again."""
        provider = ChatSSEProvider(self.user, None)
        provider.get_initial_events()
        self._post()
        self.clock += sse_provider._UNREAD_INTERVAL

        with (
            patch.object(
                sse_provider, "get_unread_counts", side_effect=RuntimeError("down")
            ),
            self.assertLogs(sse_provider.logger, level="ERROR"),
        ):
            events = provider.poll("dirty")

        self.assertEqual(
            [name for name, _data in sent(events)], ["chat.message.created"]
        )
        self.clock += sse_provider._UNREAD_INTERVAL
        self.assertEqual(self._totals(provider.poll(None)), [1])
