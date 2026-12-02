from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from workspace.chat.services import call_signaling as sig
from workspace.chat.sse_provider import SLUG
from workspace.chat.tests.call_events import call_events
from workspace.chat.tests.stream import envelopes
from workspace.core.events import Event, envelope
from workspace.core.sse_hub import get_hub
from workspace.core.sse_registry import push_user_event
from workspace.users.serializers import UserSummarySerializer

# Never saved: a signal only reads the sender's own fields.
SENDER = get_user_model()(id=3, username="carol", first_name="Carol")


class CallSignalingTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _signal(self, session, to_user_id, signal):
        with self.captureOnCommitCallbacks(execute=True):
            sig.send_signal(session, to_user_id, SENDER, signal)

    def test_a_signal_is_queued_and_wakes_its_peer_clean(self):
        session = uuid4()
        with patch.object(get_hub(), "publish") as publish:
            self._signal(session, 7, {"type": "offer"})
        publish.assert_called_once_with("chat", [7], dirty=False)
        sender = dict(UserSummarySerializer(SENDER).data)
        self.assertEqual(
            call_events(7),
            [
                (
                    "chat.call_signal.sent",
                    {
                        "call": str(session),
                        "sender": sender,
                        "signal": {"type": "offer"},
                    },
                )
            ],
        )
        (event,) = envelopes(7)
        self.assertEqual(event["actor"], sender)

    def test_reading_leaves_the_queue_as_it_was(self):
        self._signal(uuid4(), 1, {"type": "offer"})
        self.assertEqual(call_events(1), call_events(1))
        self.assertEqual(len(call_events(1)), 1)

    def test_a_signal_is_for_its_peer_alone(self):
        """Not for its sender, nor for anyone else in the call."""
        session = uuid4()
        self._signal(session, 1, {"type": "offer"})
        self._signal(session, 2, {"type": "answer"})
        self.assertEqual(
            [data["signal"]["type"] for _type, data in call_events(1)], ["offer"]
        )
        self.assertEqual(
            [data["signal"]["type"] for _type, data in call_events(2)], ["answer"]
        )
        self.assertEqual(call_events(SENDER.id), [])

    def test_a_diagnostic_signal_goes_back_to_its_sender_and_wakes_them_clean(self):
        with (
            patch.object(get_hub(), "publish") as publish,
            self.captureOnCommitCallbacks(execute=True),
        ):
            sig.send_diagnostic_signal(SENDER, "to_callee", {"type": "offer"}, "run-1")
        publish.assert_called_once_with("chat", [SENDER.id], dirty=False)
        self.assertEqual(
            call_events(SENDER.id),
            [
                (
                    "chat.call_diagnostic_signal.sent",
                    {
                        "lane": "to_callee",
                        "signal": {"type": "offer"},
                        "run_id": "run-1",
                    },
                )
            ],
        )


class ParallelSignalTests(TransactionTestCase):
    """Outside a test's transaction, which a thread's connection cannot share."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_signals_queued_at_the_same_moment_all_arrive(self):
        session = uuid4()

        def send(n):
            try:
                sig.send_signal(session, 7, SENDER, {"type": "ice", "n": n})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(send, range(40)))
        self.assertEqual(
            sorted(data["signal"]["n"] for _type, data in call_events(7)),
            list(range(40)),
        )


class DeclaredCallEventsTests(SimpleTestCase):
    def test_an_event_the_chat_stream_does_not_declare_is_refused(self):
        class CallExploded(Event):
            type = "chat.call.exploded"

        with self.assertRaises(ValueError):
            push_user_event(SLUG, 1, envelope(CallExploded, {}))
