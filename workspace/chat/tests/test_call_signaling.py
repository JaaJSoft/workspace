from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import SimpleTestCase

from workspace.chat.services import call_signaling as sig
from workspace.chat.tests.call_events import call_events


class CallSignalingTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_a_pushed_event_is_queued_under_its_name(self):
        sig.push_call_event(1, "call_started", {"session_id": "s1"})
        self.assertEqual(call_events(1), [{"type": "call_started", "session_id": "s1"}])

    def test_reading_leaves_the_queue_as_it_was(self):
        sig.push_call_event(1, "call_started", {})
        self.assertEqual(call_events(1), call_events(1))
        self.assertEqual(len(call_events(1)), 1)

    def test_each_user_has_a_queue_of_their_own(self):
        sig.push_call_event(1, "call_started", {})
        sig.push_call_event(2, "call_ended", {})
        self.assertEqual([e["type"] for e in call_events(1)], ["call_started"])
        self.assertEqual([e["type"] for e in call_events(2)], ["call_ended"])

    def test_signals_queued_at_the_same_moment_all_arrive(self):
        session = uuid4()
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(
                pool.map(
                    lambda n: sig.send_signal(session, 7, 3, {"type": "ice", "n": n}),
                    range(40),
                )
            )
        self.assertEqual(
            sorted(e["signal"]["n"] for e in call_events(7)), list(range(40))
        )

    def test_a_signal_is_queued_and_wakes_its_peer_clean(self):
        session = uuid4()
        with patch("workspace.core.sse_registry.notify_sse") as mock_notify:
            sig.send_signal(
                session, to_user_id=7, from_user_id=3, signal={"type": "offer"}
            )
        mock_notify.assert_called_once_with("chat", 7, dirty=False)
        self.assertEqual(
            call_events(7),
            [
                {
                    "type": "call_signal",
                    "session_id": str(session),
                    "from_user_id": 3,
                    "signal": {"type": "offer"},
                }
            ],
        )

    def test_an_event_the_chat_stream_does_not_declare_is_refused(self):
        with self.assertRaises(ValueError):
            sig.push_call_event(1, "call_exploded", {})
