"""The stream over a real Redis: an event announced by one process reaches a
stream another one serves.

Everywhere else the tests run on the in-memory log and the hub of a single
process, so nothing but this exercises the Redis stream entries, the pipelines
and the Pub/Sub subscription together. It runs against the server named by
``WORKSPACE_TEST_REDIS_URL`` (see ``test_event_log`` for a local one).
"""

import os
import uuid
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.core import event_log, sse_hub
from workspace.core.event_log import RedisEventLog
from workspace.core.events import emit
from workspace.core.sse_hub import SSEHub
from workspace.core.sse_registry import push_event, read_user_events
from workspace.core.tests.streams import OpenStream
from workspace.files.events import LockReleased

REDIS_URL = os.environ.get("WORKSPACE_TEST_REDIS_URL")

User = get_user_model()

# Longer than Redis takes to hand a message over, short enough for a test
# that expects none.
_DELIVERY_SECONDS = 5
_SILENCE_SECONDS = 0.3


@skipUnless(REDIS_URL, "needs a Redis server (WORKSPACE_TEST_REDIS_URL)")
class StreamOverRedisTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import redis

        cls.redis = redis.Redis.from_url(REDIS_URL)
        # Two hubs, as two processes have one each: what announces, and what
        # serves the streams. On a single one a publish Redis refused would
        # still wake them, the hub falling back on its own streams. The
        # listener of the second is a daemon thread, and ends with the run.
        cls.hub = SSEHub(lambda: cls.redis)
        cls.serving = SSEHub(lambda: cls.redis)
        probe = cls.serving.subscribe(0)
        # Redis confirms the subscription, and the hub wakes every stream:
        # from here on a publish finds a listener.
        assert probe.wait(timeout=_DELIVERY_SECONDS), "the hub never subscribed"
        probe.close()

    def setUp(self):
        prefix = f"test-events:{uuid.uuid4().hex}:"
        self.log = RedisEventLog(lambda: self.redis, prefix=prefix)
        self.addCleanup(self._drop, prefix)
        for target, value in ((event_log, self.log), (sse_hub, self.hub)):
            name = "_log" if target is event_log else "_hub"
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Ids no other run of the suite on the same server waits on.
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")

    def _drop(self, prefix):
        keys = list(self.redis.scan_iter(match=f"{prefix}*"))
        if keys:
            self.redis.delete(*keys)

    def _waiting(self, user):
        subscription = self.serving.subscribe(user.pk)
        self.addCleanup(subscription.close)
        return subscription

    def test_an_event_wakes_the_streams_of_its_recipients_and_no_other(self):
        alices, bobs = self._waiting(self.alice), self._waiting(self.bob)

        push_event("x", [self.alice.pk], {"type": "x.thing.happened", "data": {}})

        self.assertEqual(alices.wait(timeout=_DELIVERY_SECONDS), {"x": True})
        self.assertEqual(bobs.wait(timeout=_SILENCE_SECONDS), {})
        entries, _position = read_user_events("x", self.alice.pk)
        self.assertEqual(
            [event["type"] for _at, event in entries], ["x.thing.happened"]
        )

    def test_a_clean_event_wakes_its_stream_clean(self):
        alices = self._waiting(self.alice)

        push_event(
            "x", [self.alice.pk], {"type": "x.signal.sent", "data": {}}, dirty=False
        )

        self.assertEqual(alices.wait(timeout=_DELIVERY_SECONDS), {"x": False})

    def test_an_event_for_many_people_costs_two_round_trips(self):
        """One for the entries, one for the wake-ups, however many they are."""
        recipients = list(range(1000, 1200))
        with patch.object(self.redis, "pipeline", wraps=self.redis.pipeline) as sent:
            with patch.object(
                self.redis, "execute_command", wraps=self.redis.execute_command
            ) as alone:
                push_event("x", recipients, {"type": "x.thing.happened", "data": {}})

        self.assertEqual(sent.call_count, 2)
        alone.assert_not_called()
        self.assertEqual(len(self.log.read(recipients[-1])), 1)

    def test_an_emitted_event_comes_out_of_the_stream_of_who_it_is_for(self):
        """End to end: ``emit()``, the log, the wake-up, the stream's read."""
        from django.core.files.base import ContentFile

        from workspace.files.services import tree

        file = tree.create_file(self.alice, "a.txt", None, content=ContentFile(b"a"))
        stream = OpenStream(self.alice, "files")
        alices = self._waiting(self.alice)

        with self.captureOnCommitCallbacks(execute=True):
            emit(LockReleased, file, actor=self.bob)

        notified = alices.wait(timeout=_DELIVERY_SECONDS)
        self.assertEqual(notified, {"files": True})
        ((name, data),) = stream.wake(*notified)
        self.assertEqual((name, data["file"]), ("files.lock.released", str(file.uuid)))

    def test_a_stream_opened_again_resumes_from_a_position_redis_gave(self):
        push_event("files", [self.alice.pk], _progress("seen"))
        left_at = OpenStream(self.alice, "files").cursor
        push_event("files", [self.alice.pk], _progress("missed"))

        reopened = OpenStream(self.alice, "files", cursor=left_at)

        self.assertEqual([data["uuid"] for _name, data in reopened.open()], ["missed"])


def _progress(uuid_):
    return {"type": "files.operation.progressed", "data": {"uuid": uuid_}}
