"""Tests for workspace.core.sse_registry.

Covers notify_sse's Redis-failure fallback path - in particular that the
user_id written to the warning log is scrubbed of CR/LF so a crafted
identifier cannot forge fake log lines (CWE-117, py/log-injection) - and the
per-user event mailbox: its cursor semantics, the read-time supersede
collapse, and the three ways it used to drop events (a second tab draining it
first, a reconnect with no way to resume, a lock that gave up).
"""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import orjson
from django.core.cache import cache
from django.test import TestCase

from workspace.core import sse_registry


def _event(event_type, data=None):
    """What the mailbox reads of an event: its type and its data."""
    return {"type": event_type, "data": data or {}}


class NotifySseLogInjectionTests(TestCase):
    def test_redis_failure_log_scrubs_user_id(self):
        """A user_id carrying CR/LF must not break the warning into extra lines."""
        redis = MagicMock()
        redis.publish.side_effect = RuntimeError("boom")

        with patch.object(sse_registry, "_get_redis", return_value=redis):
            with self.assertLogs("workspace.core.sse_registry", level="WARNING") as cm:
                sse_registry.notify_sse("chat", "42\r\nForged log line")

        # One record only, and its rendered message stays on conceptual single
        # fields: no raw CR/LF from the user-controlled id leaks into the output.
        self.assertEqual(len(cm.records), 1)
        message = cm.records[0].getMessage()
        self.assertNotIn("\r", message)
        self.assertNotIn("\n", message)
        self.assertIn("42Forged log line", message)


class NotifySseDirtyTests(TestCase):
    def tearDown(self):
        cache.clear()

    def test_the_notification_says_whether_the_provider_is_dirty(self):
        redis = MagicMock()

        with patch.object(sse_registry, "_get_redis", return_value=redis):
            sse_registry.notify_sse("chat", 7)
            sse_registry.notify_sse("chat", 7, dirty=False)

        payloads = [orjson.loads(call.args[1]) for call in redis.publish.call_args_list]
        self.assertEqual(
            payloads,
            [{"provider": "chat", "dirty": True}, {"provider": "chat", "dirty": False}],
        )

    def test_without_redis_a_clean_wake_up_flags_nothing(self):
        """The polling stream reads every provider on its timer anyway."""
        with patch.object(sse_registry, "_get_redis", return_value=None):
            sse_registry.notify_sse("chat", 7, dirty=False)
            self.assertIsNone(cache.get("sse:chat:last_event:7"))

            sse_registry.notify_sse("chat", 7)
            self.assertIsNotNone(cache.get("sse:chat:last_event:7"))


class UserEventMailboxTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _read(self, slug, user_id, cursor=0):
        from workspace.core.sse_registry import read_user_events

        entries, cursor = read_user_events(slug, user_id, cursor)
        return [(event["type"], event["data"]) for _seq, event in entries], cursor

    def test_push_then_read_round_trips_and_advances_the_cursor(self):
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a", {"n": 1}))
        push_user_event("x", 7, _event("a", {"n": 2}))
        events, cursor = self._read("x", 7)
        self.assertEqual(events, [("a", {"n": 1}), ("a", {"n": 2})])
        self.assertEqual(self._read("x", 7, cursor), ([], cursor))

    def test_mailboxes_are_per_slug_and_per_user(self):
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        self.assertEqual(self._read("y", 7)[0], [])
        self.assertEqual(self._read("x", 8)[0], [])
        self.assertEqual(len(self._read("x", 7)[0]), 1)

    def test_supersedes_keeps_only_the_newest_payload_for_a_key(self):
        from workspace.core.sse_registry import push_user_event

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
            self._read("x", 7)[0],
            [("a", {"job": "2", "p": 0}), ("a", {"job": "1", "p": 90})],
        )

    def test_supersedes_applies_to_every_reader_independently(self):
        """The collapse is a read-time view, not a destructive edit of the log."""
        from workspace.core.sse_registry import push_user_event

        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 10}), supersedes=("job", "1")
        )
        push_user_event(
            "x", 7, _event("a", {"job": "1", "p": 90}), supersedes=("job", "1")
        )
        self.assertEqual(self._read("x", 7)[0], [("a", {"job": "1", "p": 90})])
        self.assertEqual(self._read("x", 7)[0], [("a", {"job": "1", "p": 90})])

    def test_push_wakes_the_stream(self):
        from workspace.core.sse_registry import push_user_event

        with patch("workspace.core.sse_registry.notify_sse") as notify:
            push_user_event("x", 7, _event("a"))
        notify.assert_called_once_with("x", 7, dirty=True)

    def test_two_readers_of_the_same_user_both_receive_every_event(self):
        """Regression: one tab's read used to empty the mailbox for the other."""
        from workspace.core.sse_registry import push_user_event

        tab_a = tab_b = 0
        push_user_event("x", 7, _event("a"))

        events_a, tab_a = self._read("x", 7, tab_a)
        events_b, tab_b = self._read("x", 7, tab_b)

        self.assertEqual(events_a, [("a", {})])
        self.assertEqual(events_b, [("a", {})])

        push_user_event("x", 7, _event("b"))
        self.assertEqual(self._read("x", 7, tab_a)[0], [("b", {})])
        self.assertEqual(self._read("x", 7, tab_b)[0], [("b", {})])

    def test_a_reader_resuming_from_a_cursor_gets_what_it_missed(self):
        """Regression: events queued while no stream listened were never sent."""
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        _events, cursor = self._read("x", 7)

        # Stream is down here - forced reconnect, network drop, page navigation.
        push_user_event("x", 7, _event("b"))
        push_user_event("x", 7, _event("c"))

        self.assertEqual(self._read("x", 7, cursor)[0], [("b", {}), ("c", {})])

    def test_a_push_landing_mid_read_is_delivered_by_the_next_read(self):
        """Regression: a drain used to clear whatever a concurrent push added."""
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        real_get_many = cache.get_many

        def racing_get_many(keys, *args, **kwargs):
            found = real_get_many(keys, *args, **kwargs)
            push_user_event("x", 7, _event("b"))
            return found

        with patch.object(cache, "get_many", side_effect=racing_get_many):
            events, cursor = self._read("x", 7)

        self.assertEqual(events, [("a", {})])
        self.assertEqual(self._read("x", 7, cursor)[0], [("b", {})])

    def test_a_reserved_sequence_number_is_not_skipped_before_its_entry_lands(self):
        """Regression: taking the number and writing the entry are two
        round-trips, and a read landing between them used to carry its cursor
        past an event whose entry was still in flight."""
        from workspace.core.sse_registry import push_user_event, read_user_events

        push_user_event("x", 7, _event("a"))
        real_set = cache.set
        mid_push = {}

        def read_between_the_two_writes(key, value, *args, **kwargs):
            if "read" not in mid_push:
                mid_push["read"] = read_user_events("x", 7, 0)
            return real_set(key, value, *args, **kwargs)

        with patch.object(cache, "set", side_effect=read_between_the_two_writes):
            push_user_event("x", 7, _event("b"))

        entries, cursor = mid_push["read"]
        self.assertEqual([event["type"] for _seq, event in entries], ["a"])
        self.assertEqual(self._read("x", 7, cursor)[0], [("b", {})])

    def test_a_number_taken_below_an_entry_is_not_skipped_before_its_entry_lands(
        self,
    ):
        """Regression: of two pushes at the same moment, the one that took the
        lower number can write last. A read in between used to carry its
        cursor past that number, and the stream never got its event."""
        from workspace.core.sse_registry import _entry_key, _next_seq, push_user_event

        slow = _next_seq("x", 7)
        push_user_event("x", 7, _event("fast"))

        events, cursor = self._read("x", 7)
        self.assertEqual((events, cursor), ([], 0))

        entry = {"seq": slow, "at": time.time(), "event": _event("slow")}
        cache.set(_entry_key("x", 7, slow), entry)

        events, cursor = self._read("x", 7, cursor)
        self.assertEqual(events, [("slow", {}), ("fast", {})])
        self.assertEqual(cursor, 2)

    def test_a_number_whose_entry_never_comes_does_not_stall_the_cursor(self):
        """Its entry expired, or its push died: once a push has had the time
        to write, the entries queued after it carry the cursor forward."""
        from workspace.core.sse_registry import _entry_key, push_user_event

        push_user_event("x", 7, _event("a"))
        push_user_event("x", 7, _event("b"))
        cache.delete(_entry_key("x", 7, 1))  # aged out of the retention window

        with patch.object(sse_registry, "_MAILBOX_WRITE_GRACE", 0):
            events, cursor = self._read("x", 7)

        self.assertEqual(events, [("b", {})])
        self.assertEqual(cursor, 2)

    def test_concurrent_pushes_all_get_a_sequence_number_of_their_own(self):
        """No read-modify-write of a shared list, so no lock left to lose."""
        import threading

        from workspace.core.sse_registry import push_user_event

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

        events, _cursor = self._read("x", 7)
        self.assertEqual(len(events), 80)
        self.assertEqual(len({(data["who"], data["n"]) for _type, data in events}), 80)

    def test_a_cursor_from_an_expired_mailbox_rewinds_instead_of_swallowing(self):
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        cache.clear()  # the whole mailbox, counter included, ages out
        push_user_event("x", 7, _event("b"))

        self.assertEqual(self._read("x", 7, 50)[0], [("b", {})])

    def test_an_entry_queued_in_another_shape_is_left_out(self):
        """While two versions run, the older one queues what this one cannot
        read: dropped, and the cursor goes past it to what follows."""
        from workspace.core.sse_registry import _entry_key, _next_seq, push_user_event

        seq = _next_seq("x", 7)
        cache.set(
            _entry_key("x", 7, seq),
            {"seq": seq, "at": time.time(), "type": "a", "data": {"n": 1}},
        )
        push_user_event("x", 7, _event("b"))

        events, cursor = self._read("x", 7)
        self.assertEqual(events, [("b", {})])
        self.assertEqual(cursor, 2)

    def test_a_signal_read_past_its_lifetime_is_left_out(self):
        """Someone typing, replayed to a phone that slept through it: the
        cursor goes past it, and what follows is still told."""
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("typing"), lifetime=10)
        push_user_event("x", 7, _event("message"))
        self.assertEqual(self._read("x", 7)[0], [("typing", {}), ("message", {})])

        later = time.time() + 11
        with patch.object(sse_registry.time, "time", return_value=later):
            events, cursor = self._read("x", 7)

        self.assertEqual(events, [("message", {})])
        self.assertEqual(cursor, 2)

    def test_one_push_reaches_several_users(self):
        from workspace.core.sse_registry import push_event

        with patch.object(sse_registry, "notify_sse") as notify:
            push_event("x", {7, 8}, _event("a", {"n": 1}), dirty=False)

        for user_id in (7, 8):
            self.assertEqual(self._read("x", user_id), ([("a", {"n": 1})], 1))
        self.assertEqual(self._read("x", 9), ([], 0))
        self.assertCountEqual(
            [call.args + (call.kwargs["dirty"],) for call in notify.call_args_list],
            [("x", 7, False), ("x", 8, False)],
        )

    def test_a_counter_that_expired_starts_again(self):
        from workspace.core.sse_registry import _MAILBOX_SEQ_KEY, _next_seq

        self.assertEqual(_next_seq("x", 7), 1)
        self.assertEqual(_next_seq("x", 7), 2)
        cache.delete(_MAILBOX_SEQ_KEY.format(slug="x", user_id=7))

        self.assertEqual(_next_seq("x", 7), 1)

    def test_replay_is_bounded_by_the_window(self):
        from workspace.core import sse_registry as registry

        with patch.object(registry, "_MAILBOX_MAX_REPLAY", 3):
            for n in range(6):
                registry.push_user_event("x", 7, _event("a", {"n": n}))
            events, cursor = self._read("x", 7)

        self.assertEqual([data["n"] for _type, data in events], [3, 4, 5])
        self.assertEqual(cursor, 6)


class MailboxProviderTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _provider(self, last_event_id=None):
        from workspace.core.sse_registry import MailboxSSEProvider

        class Provider(MailboxSSEProvider):
            slug = "x"

        return Provider(SimpleNamespace(id=7), last_event_id)

    def test_a_fresh_connection_starts_at_the_head(self):
        """The page just rendered from the database; don't replay its own past."""
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("old"))
        provider = self._provider()
        self.assertEqual(provider.get_initial_events(), [])

        push_user_event("x", 7, _event("new"))
        self.assertEqual(provider.poll(None), [(_event("new"), "2")])

    def test_a_resumed_connection_replays_from_its_last_event_id(self):
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        push_user_event("x", 7, _event("b"))

        provider = self._provider("1")
        self.assertEqual(provider.get_initial_events(), [(_event("b"), "2")])

    def test_an_unusable_last_event_id_falls_back_to_the_head(self):
        from workspace.core.sse_registry import push_user_event

        push_user_event("x", 7, _event("a"))
        self.assertEqual(self._provider("not-a-number").get_initial_events(), [])

    def test_an_idle_poll_still_drains_the_mailbox(self):
        """A publish that raced the subscribe must not wait for the next one."""
        from workspace.core.sse_registry import push_user_event

        provider = self._provider()
        push_user_event("x", 7, _event("a"))
        self.assertEqual(provider.poll(None), [(_event("a"), "1")])


class DeclaredEventNamesTests(TestCase):
    """A push goes out under its type, which has to be one pages can listen
    to: one an event class declares for the stream of the slug."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_a_push_under_a_declared_name_is_queued(self):
        sse_registry.push_user_event("files", 7, _event("files.operation.progressed"))
        self.assertEqual(sse_registry.mailbox_head("files", 7), 1)

    def test_a_push_under_an_undeclared_name_is_refused(self):
        for event_type in ("operation", "files.operation", "exploded", ""):
            with self.subTest(event_type=event_type), self.assertRaises(ValueError):
                sse_registry.push_user_event("files", 7, _event(event_type))
        self.assertEqual(sse_registry.mailbox_head("files", 7), 0)

    def test_a_clean_push_wakes_the_stream_clean(self):
        with patch.object(sse_registry, "notify_sse") as notify:
            sse_registry.push_user_event("x", 7, _event("a"), dirty=False)
        notify.assert_called_once_with("x", 7, dirty=False)
