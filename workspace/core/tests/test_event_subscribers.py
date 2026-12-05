"""``@on_event``: the server code that reads events, and when it runs."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import SimpleTestCase, TestCase
from rest_framework import serializers

from workspace.common.task_priority import (
    BACKGROUND_PRIORITY,
    INTERACTIVE_PRIORITY,
    LOW_PRIORITY,
    NORMAL_PRIORITY,
)
from workspace.core import events
from workspace.core.checks import check_event_subscribers
from workspace.core.events import (
    Event,
    emit,
    event_registry,
    on_event,
    run_subscriber,
    subscriber_name,
    subscriber_registry,
)
from workspace.core.sse_registry import read_user_events
from workspace.core.tasks import run_event_subscriber

User = get_user_model()

# No provider is registered under this slug: the log takes these types as
# they come.
STREAM = "subscribers-under-test"


class NoteSaved(Event):
    type = "notes.note.saved"
    stream = STREAM

    uuid = serializers.CharField()

    @staticmethod
    def recipients(note, context):
        return note["readers"]


class NoteTrashed(NoteSaved):
    type = "notes.note.trashed"


class CursorMoved(NoteSaved):
    type = "notes.cursor.moved"
    ephemeral = True


class _EmptyRegistry:
    """Only the subscribers a test declares, and the app's own back after."""

    def setUp(self):
        super().setUp()
        registered = patch.dict(subscriber_registry._subscribers, clear=True)
        registered.start()
        self.addCleanup(registered.stop)


class QueuedOnEmitTests(_EmptyRegistry, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice")

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        queue = patch.object(run_event_subscriber, "apply_async")
        self.apply_async = queue.start()
        self.addCleanup(queue.stop)
        self.note = {"uuid": "n-1", "readers": [self.alice.pk]}

    def _emit(self, event_cls=NoteSaved, note=None, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            emit(event_cls, note or self.note, **kwargs)

    def _queued(self):
        return [
            (call.args[0][0], call.kwargs["priority"])
            for call in self.apply_async.call_args_list
        ]

    def test_a_subscriber_is_queued_with_the_event_the_stream_sends(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        self._emit(actor=self.alice)

        (call,) = self.apply_async.call_args_list
        name, event = call.args[0]
        entries, _position = read_user_events(STREAM, self.alice.pk)
        self.assertEqual(name, subscriber_name(handler))
        self.assertEqual(event, entries[0][1])
        self.assertEqual(event["data"], {"uuid": "n-1"})
        self.assertEqual(event["actor"]["username"], "alice")

    def test_it_goes_out_at_the_priority_its_subscriber_names(self):
        @on_event("notes.note.saved")
        def soon(event):
            pass

        @on_event("notes.note.saved", priority=LOW_PRIORITY)
        def later(event):
            pass

        self._emit()

        self.assertEqual(
            self._queued(),
            [
                (subscriber_name(soon), NORMAL_PRIORITY),
                (subscriber_name(later), LOW_PRIORITY),
            ],
        )

    def test_a_prefix_hears_every_type_under_it(self):
        @on_event("notes.note.*")
        def handler(event):
            pass

        self._emit(NoteSaved)
        self._emit(NoteTrashed)

        types = [call.args[0][1]["type"] for call in self.apply_async.call_args_list]
        self.assertEqual(types, ["notes.note.saved", "notes.note.trashed"])

    def test_several_types_are_one_subscriber(self):
        @on_event("notes.note.saved", "notes.note.trashed")
        def handler(event):
            pass

        self._emit(NoteSaved)
        self._emit(NoteTrashed)

        self.assertEqual(len(self.apply_async.call_args_list), 2)

    def test_another_type_queues_nothing(self):
        @on_event("notes.note.trashed")
        def handler(event):
            pass

        self._emit(NoteSaved)

        self.apply_async.assert_not_called()

    def test_an_event_nobody_is_told_still_reaches_its_subscribers(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        self._emit(note={"uuid": "n-2", "readers": []})

        (call,) = self.apply_async.call_args_list
        self.assertEqual(call.args[0][1]["data"], {"uuid": "n-2"})

    def test_an_ephemeral_event_reaches_no_subscriber(self):
        @on_event("notes.*")
        def handler(event):
            pass

        self._emit(CursorMoved)

        self.apply_async.assert_not_called()
        entries, _position = read_user_events(STREAM, self.alice.pk)
        self.assertEqual(len(entries), 1)

    def test_nothing_is_queued_before_the_commit(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        with self.captureOnCommitCallbacks(execute=True):
            emit(NoteSaved, self.note)
            self.apply_async.assert_not_called()
        self.apply_async.assert_called_once()

    def test_a_write_rolled_back_queues_nothing(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    emit(NoteSaved, self.note)
                    raise RuntimeError
            except RuntimeError:
                pass

        self.apply_async.assert_not_called()

    def test_a_stream_that_cannot_be_told_costs_the_subscribers_nothing(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        with patch.object(events, "push_event", side_effect=ConnectionError):
            self._emit()

        self.apply_async.assert_called_once()

    def test_an_emission_can_make_its_subscribers_less_urgent(self):
        """An event of a bulk job: behind what people are waiting for."""

        @on_event("notes.note.saved")
        def usual(event):
            pass

        @on_event("notes.note.saved", priority=BACKGROUND_PRIORITY)
        def housekeeping(event):
            pass

        self._emit(priority=LOW_PRIORITY)

        self.assertEqual(
            self._queued(),
            [
                (subscriber_name(usual), LOW_PRIORITY),
                (subscriber_name(housekeeping), BACKGROUND_PRIORITY),
            ],
        )

    def test_an_emission_never_makes_a_subscriber_more_urgent(self):
        @on_event("notes.note.saved", priority=LOW_PRIORITY)
        def later(event):
            pass

        self._emit(priority=INTERACTIVE_PRIORITY)

        self.assertEqual(self._queued(), [(subscriber_name(later), LOW_PRIORITY)])

    def test_an_emission_can_hold_its_subscribers_back(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        self._emit(delay=60)

        (call,) = self.apply_async.call_args_list
        self.assertEqual(call.kwargs["countdown"], 60)

    def test_a_subscriber_runs_at_once_unless_held_back(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        self._emit()

        (call,) = self.apply_async.call_args_list
        self.assertNotIn("countdown", call.kwargs)

    def test_neither_option_is_part_of_the_event(self):
        @on_event("notes.note.saved")
        def handler(event):
            pass

        self._emit(priority=LOW_PRIORITY, delay=60)

        (call,) = self.apply_async.call_args_list
        _name, event = call.args[0]
        self.assertEqual(event["data"], {"uuid": "n-1"})
        self.assertNotIn("priority", event)
        self.assertNotIn("delay", event)

    def test_a_subscriber_that_cannot_be_queued_costs_nobody_else(self):
        @on_event("notes.note.saved")
        def lost(event):
            pass

        @on_event("notes.note.saved")
        def kept(event):
            pass

        self.apply_async.side_effect = [ConnectionError("broker down"), None]

        with self.assertLogs(events.logger, "ERROR"):
            self._emit()

        self.assertEqual(self.apply_async.call_count, 2)
        entries, _position = read_user_events(STREAM, self.alice.pk)
        self.assertEqual(len(entries), 1)


class RunSubscriberTests(_EmptyRegistry, SimpleTestCase):
    EVENT = {"id": "e-1", "type": "notes.note.saved", "data": {"uuid": "n-1"}}

    def test_the_task_hands_the_event_to_the_function(self):
        seen = []

        @on_event("notes.note.saved")
        def handler(event):
            seen.append(event)

        run_event_subscriber(subscriber_name(handler), self.EVENT)

        self.assertEqual(seen, [self.EVENT])

    def test_a_name_nothing_answers_to_is_skipped(self):
        """A task queued before a deploy that removed its subscriber."""
        with self.assertLogs(events.logger, "WARNING"):
            run_subscriber("gone.module.handler", self.EVENT)

    def test_a_function_that_raises_is_logged_and_goes_no_further(self):
        @on_event("notes.note.saved")
        def handler(event):
            raise ValueError("boom")

        with self.assertLogs(events.logger, "ERROR") as logs:
            run_subscriber(subscriber_name(handler), self.EVENT)

        self.assertIn(subscriber_name(handler), logs.output[0])


class RegistryTests(_EmptyRegistry, SimpleTestCase):
    def test_the_decorator_hands_the_function_back(self):
        def handler(event):
            pass

        self.assertIs(on_event("notes.note.saved")(handler), handler)

    def test_a_function_declared_again_is_fine(self):
        def handler(event):
            pass

        on_event("notes.note.saved")(handler)
        on_event("notes.note.saved")(handler)

        self.assertEqual(len(subscriber_registry.all()), 1)

    def test_two_functions_cannot_share_a_name(self):
        """A task finds its function by name: two under one would run one."""

        def make():
            def handler(event):
                pass

            return handler

        on_event("notes.note.saved")(make())
        with self.assertRaises(ValueError):
            on_event("notes.note.saved")(make())


class SystemCheckTests(_EmptyRegistry, SimpleTestCase):
    def setUp(self):
        super().setUp()
        declared = patch.dict(event_registry._events)
        declared.start()
        self.addCleanup(declared.stop)
        event_registry.register(NoteSaved, CursorMoved)

    def _complaints(self):
        return [error.msg for error in check_event_subscribers(None)]

    def test_a_type_an_event_declares_passes(self):
        @on_event("notes.note.saved", "notes.*")
        def handler(event):
            pass

        self.assertEqual(self._complaints(), [])

    def test_a_type_nothing_declares_is_reported(self):
        """A typo raises nothing by itself: the function just never runs."""

        @on_event("notes.note.saved", "notes.note.savd")
        def handler(event):
            pass

        (complaint,) = self._complaints()
        self.assertIn("'notes.note.savd'", complaint)
        self.assertIn(subscriber_name(handler), complaint)

    def test_a_type_that_is_only_ephemeral_is_reported(self):
        @on_event("notes.cursor.*")
        def handler(event):
            pass

        (complaint,) = self._complaints()
        self.assertIn("'notes.cursor.*'", complaint)


class TheAppAsItStandsTests(SimpleTestCase):
    def test_every_subscriber_names_an_event_it_is_sent(self):
        self.assertEqual(check_event_subscribers(None), [])
