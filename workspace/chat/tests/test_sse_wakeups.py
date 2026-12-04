"""What a chat wake-up costs the stream of each recipient, end to end.

An event goes through the real log and the real hub of a process into the
stream loop of the recipient, which polls a real ``ChatSSEProvider``. The hub
is the one of a process without Redis: whoever announces wakes its streams.
"""

from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from workspace.chat.models import Conversation, ConversationMember
from workspace.chat.services.call_signaling import send_signal
from workspace.chat.services.posting import post_message
from workspace.chat.sse_provider import ChatSSEProvider
from workspace.core import sse_hub
from workspace.core.sse_hub import SSEHub
from workspace.core.sse_registry import log_head
from workspace.core.views import sse

User = get_user_model()


class ChatWakeUpTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        for user in (self.alice, self.bob):
            ConversationMember.objects.create(conversation=self.conv, user=user)

        self.hub = SSEHub()
        patcher = patch.object(sse_hub, "_hub", self.hub)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Bob's page is open before anything happens: his stream waits, and
        # stands at the end of his log.
        self.bobs_tab = self.hub.subscribe(self.bob.id)
        self.bobs_place = log_head(self.bob.id)

        # Built ahead: opening a stream costs queries of its own.
        self.provider = ChatSSEProvider(self.bob)
        self.provider.get_initial_events = list

    def tearDown(self):
        cache.clear()

    def _bobs_stream(self):
        """One pass of Bob's stream loop, as the SSE lines it writes."""
        hub = MagicMock()
        hub.subscribe.return_value = self.bobs_tab
        request = RequestFactory().get(
            "/api/v1/stream", {"last_event_id": self.bobs_place}
        )
        request.user = self.bob
        # The pass is over at once, long before the stream asks again
        # whether it may run: that look has a query of its own.
        clock = iter([0.0, 0.0, 0.0])
        with (
            patch.object(sse, "_MAX_CONNECTION_SECONDS", 1),
            patch.object(sse, "get_hub", return_value=hub),
            patch.object(sse, "_init_providers", return_value={"chat": self.provider}),
            patch.object(sse.time, "monotonic", lambda: next(clock, 999.0)),
            # A stream hands its connection back before it waits. On a server
            # with a pool that is the test's own, taken from under its
            # transaction: the tests of the stream body hold that contract.
            patch.object(sse, "close_old_connections"),
        ):
            return "".join(sse._event_stream(request))

    def test_a_typing_ping_reaches_the_other_member_without_the_chat_queries(self):
        client = APIClient()
        client.force_authenticate(self.alice)
        with self.captureOnCommitCallbacks(execute=True):
            client.post(reverse("chat-typing", args=[self.conv.pk]))

        with self.assertNumQueries(0):
            stream = self._bobs_stream()

        self.assertIn('"type":"chat.typing.started"', stream)
        self.assertIn('"username":"alice"', stream)
        self.assertNotIn('"type":"chat.unread.changed"', stream)

    def test_a_call_signal_reaches_its_peer_without_the_chat_queries(self):
        with self.captureOnCommitCallbacks(execute=True):
            send_signal(uuid4(), self.bob.id, self.alice, {"type": "candidate"})

        with self.assertNumQueries(0):
            stream = self._bobs_stream()

        self.assertIn('"type":"chat.call_signal.sent"', stream)

    def test_a_message_still_reaches_the_other_member(self):
        with self.captureOnCommitCallbacks(execute=True):
            message = post_message(self.conv, self.alice, "hello")

        stream = self._bobs_stream()

        self.assertIn('"type":"chat.message.created"', stream)
        self.assertIn(str(message.uuid), stream)

    def test_a_message_sent_while_someone_types_is_not_held_back(self):
        """Both wake-ups coalesce before the stream looks: the dirty one wins."""
        client = APIClient()
        client.force_authenticate(self.alice)
        with self.captureOnCommitCallbacks(execute=True):
            message = post_message(self.conv, self.alice, "hello")
            client.post(reverse("chat-typing", args=[self.conv.pk]))

        stream = self._bobs_stream()

        self.assertIn(str(message.uuid), stream)
        self.assertIn('"type":"chat.typing.started"', stream)
        # The dirty wake-up is what has the counts recounted.
        self.assertIn('"type":"chat.unread.changed"', stream)
