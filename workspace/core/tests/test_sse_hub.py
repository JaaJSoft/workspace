"""The hub of a process: what wakes its SSE streams, over Redis or on its own."""

import queue
import threading
import time
from unittest.mock import MagicMock, patch

import orjson
from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase, TestCase

from workspace.core import sse_hub
from workspace.core.sse_hub import SSEHub
from workspace.core.sse_registry import sse_registry
from workspace.core.views import sse

User = get_user_model()


def _notification(user_id, slug, dirty=True):
    return {
        "type": "pmessage",
        "pattern": b"sse:user:*",
        "channel": f"sse:user:{user_id}".encode(),
        "data": orjson.dumps({"provider": slug, "dirty": dirty}),
    }


def _confirmation():
    """What Redis answers once the pattern subscription is in place."""
    return {"type": "psubscribe", "pattern": None, "channel": b"sse:user:*", "data": 1}


# Providers a resync wakes every stream for, whatever the test run registered.
_PROVIDERS = dict.fromkeys(("chat", "files"))


class FakePubSub:
    """Hands out queued messages until it is given None, and raises a queued
    exception the way a dropped connection does.

    Also answers the per-channel calls of a stream subscribing on its own, so
    that a regression is caught by what it costs rather than by a missing fake.
    """

    def __init__(self, fail=False):
        self.fail = fail
        self.patterns = []
        self.messages = queue.Queue()
        self.closed = False

    def psubscribe(self, pattern):
        self.patterns.append(pattern)

    def subscribe(self, channel):
        pass

    def unsubscribe(self, channel):
        pass

    def get_message(self, timeout=None):
        return None

    def listen(self):
        if self.fail:
            raise ConnectionError("Redis went away")
        while (message := self.messages.get(timeout=10)) is not None:
            if isinstance(message, Exception):
                raise message
            yield message

    def close(self):
        self.closed = True


class FakeRedis:
    def __init__(self, *pubsubs):
        self._pubsubs = list(pubsubs)
        self.opened = 0
        self.subscribed = threading.Event()

    def pubsub(self, **kwargs):
        self.opened += 1
        pubsub = self._pubsubs.pop(0) if len(self._pubsubs) > 1 else self._pubsubs[0]
        if not pubsub.fail:
            self.subscribed.set()
        return pubsub


def _stop(test, hub, *pubsubs):
    """End the listener thread once the test is over."""

    def stop():
        for pubsub in pubsubs:
            pubsub.messages.put(None)
        if hub._listener is not None:
            hub._listener.join(timeout=5)

    test.addCleanup(stop)


class SubscriptionTests(SimpleTestCase):
    def setUp(self):
        self.hub = SSEHub(redis_factory=None)
        # Dispatch is driven by hand: no listener thread, no Redis.
        patcher = patch.object(threading.Thread, "start")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_notification_wakes_every_stream_of_its_user_and_no_other(self):
        first_tab = self.hub.subscribe(1)
        second_tab = self.hub.subscribe(1)
        someone_else = self.hub.subscribe(2)

        self.hub._dispatch(_notification(1, "chat"))

        self.assertEqual(first_tab.wait(timeout=0), {"chat": True})
        self.assertEqual(second_tab.wait(timeout=0), {"chat": True})
        self.assertEqual(someone_else.wait(timeout=0), {})

    def test_notifications_for_one_provider_count_once(self):
        tab = self.hub.subscribe(1)

        for slug in ("chat", "chat", "files"):
            self.hub._dispatch(_notification(1, slug))

        self.assertEqual(tab.wait(timeout=0), {"chat": True, "files": True})
        self.assertEqual(tab.wait(timeout=0), {})

    def test_a_clean_notification_wakes_the_stream_without_marking_it_dirty(self):
        tab = self.hub.subscribe(1)

        self.hub._dispatch(_notification(1, "chat", dirty=False))

        self.assertEqual(tab.wait(timeout=0), {"chat": False})

    def test_a_dirty_notification_wins_over_a_clean_one_whatever_the_order(self):
        tab = self.hub.subscribe(1)

        for dirty in (False, True, False):
            self.hub._dispatch(_notification(1, "chat", dirty=dirty))

        self.assertEqual(tab.wait(timeout=0), {"chat": True})

    def test_a_notification_that_does_not_say_is_dirty(self):
        tab = self.hub.subscribe(1)

        self.hub._dispatch(
            {"channel": b"sse:user:1", "data": orjson.dumps({"provider": "chat"})}
        )

        self.assertEqual(tab.wait(timeout=0), {"chat": True})

    def test_a_closed_stream_is_no_longer_woken(self):
        closed = self.hub.subscribe(1)
        still_open = self.hub.subscribe(1)
        closed.close()

        self.hub._dispatch(_notification(1, "chat"))

        self.assertEqual(closed.wait(timeout=0), {})
        self.assertEqual(still_open.wait(timeout=0), {"chat": True})

    def test_a_malformed_notification_is_dropped(self):
        tab = self.hub.subscribe(1)

        with self.assertLogs("workspace.core.sse_hub", "WARNING"):
            self.hub._dispatch({"channel": b"sse:user:1", "data": b"not json"})
            self.hub._dispatch(
                {"channel": b"sse:user:someone", "data": b'{"provider":"chat"}'}
            )

        self.assertEqual(tab.wait(timeout=0), {})

    def test_waiting_with_nothing_notified_times_out_empty(self):
        tab = self.hub.subscribe(1)

        started = time.monotonic()
        self.assertEqual(tab.wait(timeout=0.05), {})
        self.assertGreaterEqual(time.monotonic() - started, 0.04)


class PublishTests(SimpleTestCase):
    """Telling the streams of some users that a provider has news for them."""

    def test_over_redis_every_user_is_told_in_one_round_trip(self):
        redis = MagicMock()
        pipeline = redis.pipeline.return_value
        hub = SSEHub(lambda: redis)

        hub.publish("chat", [7, 8], dirty=False)

        redis.pipeline.assert_called_once_with(transaction=False)
        self.assertEqual(
            [
                (call.args[0], orjson.loads(call.args[1]))
                for call in pipeline.publish.call_args_list
            ],
            [
                ("sse:user:7", {"provider": "chat", "dirty": False}),
                ("sse:user:8", {"provider": "chat", "dirty": False}),
            ],
        )
        pipeline.execute.assert_called_once_with()

    def test_a_notification_says_it_is_dirty_unless_told_otherwise(self):
        redis = MagicMock()
        SSEHub(lambda: redis).publish("chat", [7])

        ((_channel, payload),) = (
            call.args for call in redis.pipeline.return_value.publish.call_args_list
        )
        self.assertEqual(orjson.loads(payload), {"provider": "chat", "dirty": True})

    def test_over_redis_the_streams_are_woken_by_the_listener_alone(self):
        """Woken here as well, a stream of this process would look twice."""
        hub = SSEHub(lambda: MagicMock())
        with patch.object(threading.Thread, "start"):
            subscription = hub.subscribe(7)

        hub.publish("chat", [7])

        self.assertEqual(subscription.wait(timeout=0), {})

    def test_without_redis_the_streams_of_the_process_are_woken_directly(self):
        hub = SSEHub()
        mine, theirs = hub.subscribe(7), hub.subscribe(8)

        hub.publish("chat", [7], dirty=False)

        self.assertEqual(mine.wait(timeout=0), {"chat": False})
        self.assertEqual(theirs.wait(timeout=0), {})
        self.assertEqual(hub.transport, "memory")
        # Nothing to listen to: no thread is started for it.
        self.assertIsNone(hub._listener)

    def test_a_publish_redis_refuses_still_wakes_the_streams_of_the_process(self):
        redis = MagicMock()
        redis.pipeline.return_value.execute.side_effect = RuntimeError("boom")
        hub = SSEHub(lambda: redis)
        with patch.object(threading.Thread, "start"):
            subscription = hub.subscribe(7)

        with self.assertLogs("workspace.core.sse_hub", level="WARNING"):
            hub.publish("chat", [7])

        self.assertEqual(subscription.wait(timeout=0), {"chat": True})

    def test_the_failure_log_scrubs_the_user_ids(self):
        """An id carrying CR/LF must not break the warning into extra lines."""
        redis = MagicMock()
        redis.pipeline.side_effect = RuntimeError("boom")

        with self.assertLogs("workspace.core.sse_hub", level="WARNING") as logs:
            SSEHub(lambda: redis).publish("chat", ["42\r\nForged log line"])

        (record,) = logs.records
        message = record.getMessage()
        self.assertNotIn("\r", message)
        self.assertNotIn("\n", message)
        self.assertIn("Forged log line", message)


class ListenerTests(SimpleTestCase):
    def test_every_stream_of_the_process_shares_one_subscription(self):
        pubsub = FakePubSub()
        redis = FakeRedis(pubsub)
        hub = SSEHub(lambda: redis)
        _stop(self, hub, pubsub)

        tabs = [hub.subscribe(user_id) for user_id in (1, 1, 2)]
        self.assertTrue(redis.subscribed.wait(timeout=5))
        pubsub.messages.put(_notification(2, "chat"))

        self.assertEqual(tabs[2].wait(timeout=5), {"chat": True})
        self.assertEqual(redis.opened, 1)
        self.assertEqual(pubsub.patterns, ["sse:user:*"])

    def test_the_subscription_is_set_up_again_after_losing_redis(self):
        lost, working = FakePubSub(fail=True), FakePubSub()
        redis = FakeRedis(lost, working)
        hub = SSEHub(lambda: redis)
        _stop(self, hub, working)

        with (
            patch.object(sse_hub, "_RECONNECT_DELAY", 0),
            self.assertLogs("workspace.core.sse_hub", "WARNING"),
        ):
            tab = hub.subscribe(1)
            self.assertTrue(redis.subscribed.wait(timeout=5))
        working.messages.put(_notification(1, "chat"))

        self.assertEqual(tab.wait(timeout=5), {"chat": True})
        self.assertEqual(redis.opened, 2)
        self.assertTrue(lost.closed)

    def test_streams_opened_before_redis_confirmed_the_subscription_catch_up(self):
        """Redis drops what is published before it confirms the subscription:
        the first streams of a process poll every provider once it does."""
        pubsub = FakePubSub()
        redis = FakeRedis(pubsub)
        hub = SSEHub(lambda: redis)
        _stop(self, hub, pubsub)

        with patch.object(sse_registry, "get_all", return_value=_PROVIDERS):
            tab = hub.subscribe(1)
            pubsub.messages.put(_confirmation())

            self.assertEqual(tab.wait(timeout=5), {"chat": True, "files": True})

    def test_streams_catch_up_once_the_subscription_is_back_after_losing_redis(self):
        """What was published while the hub reconnected is gone: the open
        streams stay open, so they poll every provider instead."""
        dropped, working = FakePubSub(), FakePubSub()
        redis = FakeRedis(dropped, working)
        hub = SSEHub(lambda: redis)
        _stop(self, hub, working)

        with (
            patch.object(sse_hub, "_RECONNECT_DELAY", 0),
            patch.object(sse_registry, "get_all", return_value=_PROVIDERS),
            self.assertLogs("workspace.core.sse_hub", "WARNING"),
        ):
            tab = hub.subscribe(1)
            dropped.messages.put(_confirmation())
            # Consume the startup catch-up, so only the one after the
            # reconnection can satisfy the assertion below.
            tab.wait(timeout=5)
            dropped.messages.put(ConnectionError("Redis went away"))
            working.messages.put(_confirmation())

            self.assertEqual(tab.wait(timeout=5), {"chat": True, "files": True})


class StreamSharingTests(TestCase):
    """Through the stream itself: what each open tab costs in Redis."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sse-hub", password="p")

    def test_streams_of_one_process_open_one_redis_connection(self):
        pubsub = FakePubSub()
        redis = FakeRedis(pubsub)
        request = RequestFactory().get("/api/v1/stream")
        request.user = self.user

        with (
            patch("django_redis.get_redis_connection", return_value=redis),
            patch.object(sse_hub, "_hub", None),
            patch.object(sse, "_MAX_CONNECTION_SECONDS", -1),
            patch.object(sse, "_init_providers", return_value={}),
        ):
            for _ in range(3):
                list(sse._event_stream(request))
            hub = sse_hub.get_hub()
            _stop(self, hub, pubsub)
            self.assertTrue(redis.subscribed.wait(timeout=5))

        self.assertEqual(redis.opened, 1)
