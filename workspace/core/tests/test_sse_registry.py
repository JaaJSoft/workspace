"""Tests for workspace.core.sse_registry: queueing an event for its
recipients and reading what a user was told.

The log itself - order, positions, what it keeps - is held by
``test_event_log``. Here: the narrowing to a provider, the read-time supersede
collapse, what a read leaves out, who is woken, and the types a provider lets
through.
"""

import threading
import time
from unittest.mock import patch

from django.test import SimpleTestCase

from workspace.core import event_log, sse_hub, sse_registry
from workspace.core.event_log import START, get_event_log, parse_position
from workspace.core.sse_registry import (
    log_head,
    notify_sse,
    push_event,
    push_user_event,
    read_events,
    read_user_events,
)


def _event(event_type, data=None):
    """What the log reads of an event: its type and its data."""
    return {"type": event_type, "data": data or {}}


def _read(slug, user_id, after=None):
    entries, position = read_user_events(slug, user_id, after)
    return [(event["type"], event["data"]) for _at, event in entries], position


class QueueingTests(SimpleTestCase):
    def test_push_then_read_round_trips_and_moves_the_position(self):
        push_user_event("x", 7, _event("a", {"n": 1}))
        push_user_event("x", 7, _event("a", {"n": 2}))

        events, position = _read("x", 7)

        self.assertEqual(events, [("a", {"n": 1}), ("a", {"n": 2})])
        self.assertEqual(position, log_head(7))
        self.assertEqual(_read("x", 7, position), ([], position))

    def test_a_user_has_one_log_for_every_provider(self):
        push_user_event("x", 7, _event("a"))
        push_user_event("y", 7, _event("b"))

        entries, position = read_events(7)

        self.assertEqual(
            [(slug, event["type"]) for _at, slug, event in entries],
            [("x", "a"), ("y", "b")],
        )
        self.assertEqual(position, entries[-1][0])

    def test_a_read_can_be_narrowed_to_one_provider(self):
        push_user_event("x", 7, _event("a"))
        push_user_event("y", 7, _event("b"))

        events, position = _read("x", 7)

        self.assertEqual(events, [("a", {})])
        # The position is the log's, not the provider's: the next read starts
        # past what the other provider queued too.
        self.assertEqual(position, log_head(7))

    def test_nobody_reads_the_log_of_someone_else(self):
        push_user_event("x", 7, _event("a"))

        self.assertEqual(_read("x", 8), ([], None))
        self.assertEqual(log_head(8), START)

    def test_nothing_read_leaves_the_position_where_it_was(self):
        push_user_event("x", 7, _event("a"))
        position = log_head(7)

        self.assertEqual(read_events(7, position), ([], position))

    def test_one_push_reaches_several_users(self):
        push_event("x", {7, 8}, _event("a", {"n": 1}))

        for user_id in (7, 8):
            self.assertEqual(_read("x", user_id)[0], [("a", {"n": 1})])
        self.assertEqual(_read("x", 9)[0], [])

    def test_two_readers_of_the_same_user_both_receive_every_event(self):
        """Regression: one tab's read used to empty the mailbox for the other."""
        push_user_event("x", 7, _event("a"))

        events_a, tab_a = _read("x", 7)
        events_b, tab_b = _read("x", 7)
        self.assertEqual(events_a, [("a", {})])
        self.assertEqual(events_b, [("a", {})])

        push_user_event("x", 7, _event("b"))
        self.assertEqual(_read("x", 7, tab_a)[0], [("b", {})])
        self.assertEqual(_read("x", 7, tab_b)[0], [("b", {})])

    def test_a_reader_resuming_from_a_position_gets_what_it_missed(self):
        """Regression: events queued while no stream listened were never sent."""
        push_user_event("x", 7, _event("a"))
        _events, position = _read("x", 7)

        # Stream is down here - forced reconnect, network drop, page navigation.
        push_user_event("x", 7, _event("b"))
        push_user_event("x", 7, _event("c"))

        self.assertEqual(_read("x", 7, position)[0], [("b", {}), ("c", {})])

    def test_concurrent_pushes_are_all_queued(self):
        start = threading.Barrier(8)

        def push(worker):
            start.wait()
            for n in range(10):
                push_user_event("x", 7, _event("a", {"who": worker, "n": n}))

        threads = [threading.Thread(target=push, args=(w,)) for w in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        entries, _position = read_user_events("x", 7)
        self.assertEqual(len(entries), 80)
        self.assertEqual(
            len({(event["data"]["who"], event["data"]["n"]) for _at, event in entries}),
            80,
        )
        positions = [parse_position(at) for at, _event in entries]
        self.assertEqual(positions, sorted(set(positions)))


class SupersedingTests(SimpleTestCase):
    def test_supersedes_keeps_only_the_newest_payload_for_a_key(self):
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 10}), supersedes=("job", "1")
        )
        push_user_event(
            "x", 7, _event("a", {"job": "2", "p": 0}), supersedes=("job", "2")
        )
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 90}), supersedes=("job", "1")
        )

        self.assertEqual(
            _read("x", 7)[0],
            [("a", {"job": "2", "p": 0}), ("a", {"job": "1", "p": 90})],
        )

    def test_supersedes_applies_to_every_reader_independently(self):
        """The collapse is a read-time view, not a destructive edit of the log."""
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 10}), supersedes=("job", "1")
        )
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 90}), supersedes=("job", "1")
        )

        self.assertEqual(_read("x", 7)[0], [("a", {"job": "1", "p": 90})])
        self.assertEqual(_read("x", 7)[0], [("a", {"job": "1", "p": 90})])

    def test_an_event_replaces_whatever_earlier_one_names_the_same_value(self):
        """Not only the events sent to replace: any of its provider about
        that value, as long as it came before."""
        push_user_event("x", 7, _event("started", {"job": "1"}))
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 50}), supersedes=("job", "1")
        )
        push_user_event("x", 7, _event("finished", {"job": "1"}))

        events, _ = _read("x", 7)

        self.assertEqual(
            events, [("a", {"job": "1", "p": 50}), ("finished", {"job": "1"})]
        )

    def test_a_flood_of_events_replacing_each_other_reads_in_one_pass(self):
        """A read used to rebuild its list at every one of them: the square
        of what the log holds, once it holds thousands."""
        for n in range(3000):
            push_user_event(
                "x",
                7,
                _event("a", {"job": str(n % 3), "p": n}),
                supersedes=("job", str(n % 3)),
            )

        with patch.object(
            sse_registry, "_hashable", wraps=sse_registry._hashable
        ) as looked_up:
            events, _ = _read("x", 7)

        self.assertEqual([data["p"] for _type, data in events], [2997, 2998, 2999])
        # Twice per event (when it is read, when it is kept or not): linear.
        self.assertLessEqual(looked_up.call_count, 2 * 3000)

    def test_an_event_supersedes_nothing_of_another_provider(self):
        """Two providers share the log, and may name their things alike."""
        push_user_event("y", 7, _event("b", {"job": "1"}))
        push_user_event("x", 7, _event("a", {"job": "1"}), supersedes=("job", "1"))

        self.assertEqual(_read("y", 7)[0], [("b", {"job": "1"})])


class LeftOutTests(SimpleTestCase):
    def test_a_signal_read_past_its_lifetime_is_left_out(self):
        """Someone typing, replayed to a phone that slept through it: the
        position goes past it, and what follows is still told."""
        push_user_event("x", 7, _event("typing"), lifetime=10)
        push_user_event("x", 7, _event("message"))
        self.assertEqual(_read("x", 7)[0], [("typing", {}), ("message", {})])

        later = time.time() + 11
        with patch.object(sse_registry.time, "time", return_value=later):
            events, position = _read("x", 7)

        self.assertEqual(events, [("message", {})])
        self.assertEqual(position, log_head(7))

    def test_an_event_older_than_the_log_keeps_is_left_out(self):
        """A busy log still holds it, and a page away for that long re-syncs
        by itself: it is not handed minutes of events on top."""
        push_user_event("x", 7, _event("old"))
        later = time.time() + event_log.RETENTION_SECONDS + 1

        with patch.object(sse_registry.time, "time", return_value=later):
            push_user_event("x", 7, _event("new"))
            events, _position = _read("x", 7)

        self.assertEqual(events, [("new", {})])

    def test_a_record_queued_in_another_shape_is_left_out(self):
        """While two versions run, the other one queues what this one cannot
        read: dropped, and the position goes past it to what follows."""
        get_event_log().append([7], {"seq": 1, "type": "a", "data": {"n": 1}})
        get_event_log().append([7], "not even an object")
        push_user_event("x", 7, _event("b"))

        events, position = _read("x", 7)

        self.assertEqual(events, [("b", {})])
        self.assertEqual(position, log_head(7))

    def test_a_read_replays_no_more_than_the_log_keeps(self):
        with patch.object(sse_registry, "MAX_ENTRIES", 3):
            for n in range(6):
                push_user_event("x", 7, _event("a", {"n": n}))
            events, position = _read("x", 7)

        self.assertEqual([data["n"] for _type, data in events], [3, 4, 5])
        self.assertEqual(position, log_head(7))


class WakeUpTests(SimpleTestCase):
    def setUp(self):
        patcher = patch.object(sse_hub, "_hub", sse_hub.SSEHub())
        self.hub = patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_push_wakes_the_streams_of_everyone_it_is_for(self):
        with patch.object(self.hub, "publish") as publish:
            push_event("x", [7, 8], _event("a"))

        publish.assert_called_once_with("x", [7, 8], dirty=True)

    def test_a_clean_push_wakes_them_clean(self):
        with patch.object(self.hub, "publish") as publish:
            push_user_event("x", 7, _event("a"), dirty=False)

        publish.assert_called_once_with("x", [7], dirty=False)

    def test_the_event_is_in_the_log_before_anyone_is_woken(self):
        """A stream woken first would read a log that does not hold it yet."""
        seen = []
        with patch.object(
            self.hub,
            "publish",
            side_effect=lambda *a, **k: seen.extend(_read("x", 7)[0]),
        ):
            push_user_event("x", 7, _event("a"))

        self.assertEqual(seen, [("a", {})])

    def test_without_redis_a_push_wakes_the_stream_of_the_process(self):
        subscription = self.hub.subscribe(7)
        self.addCleanup(subscription.close)

        push_user_event("x", 7, _event("a"), dirty=False)
        notify_sse("y", 7)

        self.assertEqual(subscription.wait(timeout=0), {"x": False, "y": True})


class DeclaredEventNamesTests(SimpleTestCase):
    """A push goes out under its type, which has to be one pages can listen
    to: one an event class declares for the stream of the slug."""

    def test_a_push_under_a_declared_name_is_queued(self):
        push_user_event("files", 7, _event("files.operation.progressed"))

        self.assertEqual(len(read_user_events("files", 7)[0]), 1)

    def test_a_push_under_an_undeclared_name_is_refused(self):
        for event_type in ("operation", "files.operation", "exploded", ""):
            with self.subTest(event_type=event_type), self.assertRaises(ValueError):
                push_user_event("files", 7, _event(event_type))

        self.assertEqual(log_head(7), START)

    def test_a_type_of_another_provider_is_refused(self):
        with self.assertRaises(ValueError):
            push_user_event("files", 7, _event("chat.message.created"))
