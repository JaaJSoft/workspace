"""The two stores of the per-user event log, held to one contract.

The in-memory store always runs. The Redis one runs against a real server,
named by ``WORKSPACE_TEST_REDIS_URL``: the ``redis-live`` job in CI, and
locally::

    docker run --rm -p 127.0.0.1:6399:6379 redis:7-alpine
    WORKSPACE_TEST_REDIS_URL=redis://127.0.0.1:6399/0 \\
        uv run python manage.py test workspace.core.tests.test_event_log
"""

import os
import time
import uuid
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from workspace.core import event_log
from workspace.core.event_log import (
    START,
    MemoryEventLog,
    RedisEventLog,
    parse_position,
)

REDIS_URL = os.environ.get("WORKSPACE_TEST_REDIS_URL")

ALICE, BOB, CAROL = 7, 8, 9


class PositionTests(SimpleTestCase):
    def test_a_position_is_two_numbers(self):
        self.assertEqual(parse_position("1733130000000-3"), (1733130000000, 3))
        self.assertEqual(parse_position(START), (0, 0))

    def test_anything_else_is_no_position(self):
        for raw in ("", None, 12, "12", "12-", "-3", "a-b", "1-2-3", "1-2\n", "9" * 30):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_position(raw))

    def test_positions_compare_by_time_then_sequence(self):
        self.assertLess(parse_position("9-5"), parse_position("10-0"))
        self.assertLess(parse_position("10-0"), parse_position("10-1"))


class EventLogContract:
    """What every store answers. A subclass builds the store and empties it."""

    def make_log(self):
        raise NotImplementedError

    def empty(self, log, user_id):
        """Drop everything *user_id*'s log holds, as its expiry would."""
        raise NotImplementedError

    def setUp(self):
        self.log = self.make_log()

    def _records(self, user_id, after=None):
        return [record for _position, record in self.log.read(user_id, after)]

    def test_a_log_nobody_wrote_to_is_empty(self):
        self.assertEqual(self.log.read(ALICE), [])
        self.assertEqual(self.log.head(ALICE), START)

    def test_records_come_back_in_the_order_they_were_added(self):
        for n in range(3):
            self.log.append([ALICE], {"n": n})

        entries = self.log.read(ALICE)

        self.assertEqual(
            [record for _position, record in entries],
            [
                {"n": 0},
                {"n": 1},
                {"n": 2},
            ],
        )
        positions = [parse_position(position) for position, _record in entries]
        self.assertNotIn(None, positions)
        self.assertEqual(positions, sorted(set(positions)))

    def test_a_read_from_a_position_returns_what_follows_it(self):
        for n in range(3):
            self.log.append([ALICE], {"n": n})
        first, second, _third = (position for position, _record in self.log.read(ALICE))

        self.assertEqual(self._records(ALICE, first), [{"n": 1}, {"n": 2}])
        self.assertEqual(self._records(ALICE, second), [{"n": 2}])
        self.assertEqual(self._records(ALICE, START), [{"n": 0}, {"n": 1}, {"n": 2}])

    def test_the_head_is_where_the_next_record_follows(self):
        self.log.append([ALICE], {"n": 0})
        head = self.log.head(ALICE)
        self.assertEqual(head, self.log.read(ALICE)[-1][0])
        self.assertEqual(self.log.read(ALICE, head), [])

        self.log.append([ALICE], {"n": 1})

        self.assertEqual(self._records(ALICE, head), [{"n": 1}])

    def test_reading_takes_nothing_out(self):
        self.log.append([ALICE], {"n": 0})

        self.assertEqual(self.log.read(ALICE), self.log.read(ALICE))

    def test_one_record_reaches_the_log_of_each_user_named(self):
        self.log.append([ALICE, BOB], {"n": 0})
        self.log.append([BOB], {"n": 1})

        self.assertEqual(self._records(ALICE), [{"n": 0}])
        self.assertEqual(self._records(BOB), [{"n": 0}, {"n": 1}])
        self.assertEqual(self._records(CAROL), [])

    def test_a_record_comes_back_as_json_carries_it(self):
        self.log.append([ALICE], {"pair": (1, 2), "nested": {"none": None}})

        self.assertEqual(
            self._records(ALICE), [{"pair": [1, 2], "nested": {"none": None}}]
        )

    def test_what_json_cannot_carry_is_refused_when_added(self):
        with self.assertRaises(TypeError):
            self.log.append([ALICE], {"value": object()})

        self.assertEqual(self.log.read(ALICE), [])

    def test_a_flood_costs_a_log_its_oldest_records(self):
        """The fuse: a log is kept by the age of its records, and holds no
        more than this many."""
        with patch.object(event_log, "MAX_ENTRIES", 20):
            log = self.make_log()
            for n in range(400):
                log.append([ALICE], {"n": n})
            records = [record for _position, record in log.read(ALICE)]

        # Redis trims a stream a whole node at a time, so it may hold a few
        # more than asked: never all of them, and always the last one.
        self.assertLess(len(records), 400)
        self.assertEqual(records[-1], {"n": 399})
        self.assertEqual(records, sorted(records, key=lambda record: record["n"]))

    def test_a_position_kept_from_an_emptied_log_stays_behind_what_follows(self):
        self.log.append([ALICE], {"n": 0})
        kept = self.log.head(ALICE)
        self.empty(self.log, ALICE)
        self.assertEqual(self.log.head(ALICE), START)

        self.log.append([ALICE], {"n": 1})

        self.assertEqual(self._records(ALICE, kept), [{"n": 1}])


class MemoryEventLogTests(EventLogContract, SimpleTestCase):
    def make_log(self):
        return MemoryEventLog()

    def empty(self, log, user_id):
        log.clear()

    def test_a_clock_set_back_never_hands_out_a_position_already_passed(self):
        with patch.object(event_log.time, "time", return_value=2000.0):
            self.log.append([ALICE], {"n": 0})
        with patch.object(event_log.time, "time", return_value=1000.0):
            self.log.append([ALICE], {"n": 1})

        first, second = (parse_position(at) for at, _record in self.log.read(ALICE))
        self.assertLess(first, second)

    def test_a_log_drops_the_records_it_no_longer_keeps(self):
        """By their age, not their number: a log somebody keeps adding to
        never expires as a whole."""
        with patch.object(event_log.time, "time", return_value=1000.0):
            self.log.append([ALICE], {"n": 0})
        still_kept = 1000.0 + event_log.RETENTION_SECONDS - 1
        with patch.object(event_log.time, "time", return_value=still_kept):
            self.log.append([ALICE], {"n": 1})
        self.assertEqual(self._records(ALICE), [{"n": 0}, {"n": 1}])

        with patch.object(event_log.time, "time", return_value=still_kept + 2):
            self.log.append([ALICE], {"n": 2})

        self.assertEqual(self._records(ALICE), [{"n": 1}, {"n": 2}])

    def test_a_log_nobody_adds_to_is_forgotten_once_it_is_no_longer_kept(self):
        """As Redis expires it: a process that runs for weeks must not hold
        the last events of everyone it ever told."""
        with patch.object(event_log.time, "time", return_value=1000.0):
            self.log.append([ALICE], {"n": 0})
            kept = self.log.head(ALICE)
        still_kept = 1000.0 + event_log.RETENTION_SECONDS - 1
        with patch.object(event_log.time, "time", return_value=still_kept):
            self.log.append([BOB], {"n": 1})
        self.assertEqual(self._records(ALICE), [{"n": 0}])

        with patch.object(event_log.time, "time", return_value=still_kept + 61):
            self.log.append([BOB], {"n": 2})

        self.assertNotIn(ALICE, self.log._logs)
        self.assertEqual(self.log.head(ALICE), START)
        self.assertEqual(self._records(BOB), [{"n": 1}, {"n": 2}])
        # Positions go on from the last one handed out.
        self.log.append([ALICE], {"n": 3})
        self.assertEqual(self._records(ALICE, kept), [{"n": 3}])


class RedisAppendTests(SimpleTestCase):
    """What the Redis store does of the replies to an append, on a server
    that answers what the test tells it to."""

    def _log(self, *replies):
        pipelines = []
        for reply in replies:
            pipeline = MagicMock()
            pipeline.execute.return_value = reply
            pipelines.append(pipeline)
        redis = MagicMock()
        redis.pipeline.side_effect = pipelines
        return RedisEventLog(lambda: redis), pipelines

    def test_a_record_lost_with_a_log_that_ran_out_is_written_again(self):
        """A log expires between XADD and EXPIRE: the entry went with it, and
        EXPIRE says it found no key."""
        log, (first, again) = self._log(
            ["5-0", 0, True, "5-0", 0, False], ["6-0", 0, True]
        )

        with patch.object(event_log.time, "time", return_value=1000.0):
            log.append([ALICE, BOB], {"n": 0})

        self.assertEqual(first.xadd.call_count, 2)
        again.xadd.assert_called_once_with(
            log._key(BOB), {"record": b'{"n":0}'}, minid=self._oldest_kept_at(1000.0)
        )
        again.xtrim.assert_called_once_with(log._key(BOB), maxlen=event_log.MAX_ENTRIES)
        again.expire.assert_called_once_with(log._key(BOB), event_log.RETENTION_SECONDS)

    @staticmethod
    def _oldest_kept_at(now):
        kept_for = event_log.RETENTION_SECONDS + event_log._CLOCK_SLACK_SECONDS
        return f"{int((now - kept_for) * 1000)}-0"

    def test_a_log_is_trimmed_to_what_it_keeps_a_little_late(self):
        """Its positions are the server's clock, the trim this process's:
        what is barely too old stays, and the reader leaves it out."""
        log, (pipeline,) = self._log(["5-0", 0, True])

        with patch.object(event_log.time, "time", return_value=5000.0):
            log.append([ALICE], {"n": 0})

        oldest_kept = pipeline.xadd.call_args.kwargs["minid"]
        self.assertEqual(oldest_kept, "4640000-0")

    def test_a_record_that_cannot_be_kept_is_not_said_added(self):
        log, _pipelines = self._log(["5-0", 0, False], ["6-0", 0, False])

        with self.assertRaises(RuntimeError):
            log.append([ALICE], {"n": 0})


@skipUnless(REDIS_URL, "needs a Redis server (WORKSPACE_TEST_REDIS_URL)")
class RedisEventLogTests(EventLogContract, SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import redis

        cls.redis = redis.Redis.from_url(REDIS_URL)
        cls.addClassCleanup(cls.redis.close)

    def make_log(self):
        # A prefix per store: the server outlives the test, and other runs
        # may share it.
        prefix = f"test-events:{uuid.uuid4().hex}:"
        self.addCleanup(self._drop, prefix)
        return RedisEventLog(lambda: self.redis, prefix=prefix)

    def _drop(self, prefix):
        keys = list(self.redis.scan_iter(match=f"{prefix}*"))
        if keys:
            self.redis.delete(*keys)

    def empty(self, log, user_id):
        self.redis.delete(log._key(user_id))
        # A log empties by expiring, minutes after its last record. Deleted
        # and written to again within the millisecond of that record, it
        # would give the same position twice: let the server's clock move on.
        time.sleep(0.005)

    def test_a_log_drops_the_records_it_no_longer_keeps(self):
        """By their age, not their number: a log somebody keeps adding to
        never expires as a whole."""
        key = self.log._key(ALICE)
        long_ago = int((time.time() - 2 * event_log.RETENTION_SECONDS) * 1000)
        for n in range(300):
            self.redis.xadd(key, {"record": b'{"old":true}'}, id=f"{long_ago}-{n + 1}")

        self.log.append([ALICE], {"n": 0})

        records = self._records(ALICE)
        # Redis trims a stream a whole node at a time: most of the old ones
        # are gone, and the new one is there.
        self.assertLess(len(records), 150)
        self.assertEqual(records[-1], {"n": 0})

    def test_a_log_nobody_adds_to_expires(self):
        self.log.append([ALICE], {"n": 0})

        remaining = self.redis.ttl(self.log._key(ALICE))

        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, event_log.RETENTION_SECONDS)

    def test_a_record_for_many_is_written_in_one_round_trip(self):
        users = list(range(100, 150))
        with patch.object(
            self.redis, "pipeline", wraps=self.redis.pipeline
        ) as pipeline:
            self.log.append(users, {"n": 0})

        pipeline.assert_called_once_with(transaction=False)
        self.assertEqual({len(self.log.read(user)) for user in users}, {1})
