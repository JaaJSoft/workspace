"""``emit()``: what an event carries, who is told, and when."""

import time
from datetime import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase
from rest_framework import serializers

from workspace.core import events
from workspace.core.event_log import get_event_log
from workspace.core.events import ActorField, Event, EventRegistry, emit, envelope
from workspace.core.sse_hub import get_hub
from workspace.core.sse_registry import read_user_events

User = get_user_model()

# No provider is registered under this slug, so nothing holds these types to
# a declaration: the mailbox takes them as they come.
STREAM = "events-under-test"


class NoteSaved(Event):
    type = "notes.note.saved"
    stream = STREAM

    uuid = serializers.CharField()
    title = serializers.CharField()
    saved_by = ActorField()
    revision = serializers.SerializerMethodField()

    def get_revision(self, note) -> int:
        return self.context.get("revision", 0)

    @staticmethod
    def recipients(note, context):
        return note["readers"]


class NoteSavedQuietly(NoteSaved):
    type = "notes.note.saved_quietly"
    skip_actor = True


class CursorMoved(NoteSaved):
    type = "notes.cursor.moved"
    ephemeral = True
    lifetime = 10


class NoteProgressed(Event):
    type = "notes.export.progressed"
    stream = STREAM
    supersedes = "uuid"

    uuid = serializers.CharField()
    progress = serializers.FloatField()

    @staticmethod
    def recipients(export, context):
        return [export["owner"]]


def queued(user):
    entries, _position = read_user_events(STREAM, user.pk)
    return [event for _position, event in entries]


class EmitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", first_name="Alice")
        cls.bob = User.objects.create_user(username="bob")
        cls.carol = User.objects.create_user(username="carol")

    def setUp(self):
        cache.clear()
        self.note = {
            "uuid": "n-1",
            "title": "Minutes",
            "readers": [self.alice.pk, self.bob.pk],
        }

    def tearDown(self):
        cache.clear()

    def _emit(self, *args, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            emit(*args, **kwargs)

    def test_an_event_goes_out_in_the_shared_envelope(self):
        self._emit(NoteSaved, self.note, actor=self.alice)

        (event,) = queued(self.bob)
        self.assertEqual(
            set(event),
            {"specversion", "id", "type", "source", "subject", "time", "actor", "data"},
        )
        self.assertEqual(event["specversion"], "1.0")
        self.assertEqual(event["type"], "notes.note.saved")
        self.assertEqual(event["source"], "/notes")
        self.assertEqual(event["subject"], "n-1")
        self.assertEqual(event["actor"]["username"], "alice")
        self.assertTrue(event["time"].endswith("Z"))
        self.assertIsNotNone(datetime.fromisoformat(event["time"]).tzinfo)

    def test_the_class_builds_the_data_from_what_it_was_handed(self):
        self._emit(NoteSaved, self.note, actor=self.alice, revision=4)

        data = queued(self.bob)[0]["data"]
        self.assertEqual(
            data,
            {
                "uuid": "n-1",
                "title": "Minutes",
                "saved_by": {
                    "id": self.alice.pk,
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "",
                    "avatar_url": data["saved_by"]["avatar_url"],
                },
                "revision": 4,
            },
        )

    def test_the_actor_is_told_like_everyone_else(self):
        """Their other pages follow what this one did."""
        self._emit(NoteSaved, self.note, actor=self.alice)

        self.assertEqual(len(queued(self.alice)), 1)
        self.assertEqual(len(queued(self.bob)), 1)
        self.assertEqual(queued(self.carol), [])

    def test_everyone_is_handed_the_same_event(self):
        self._emit(NoteSaved, self.note, actor=self.alice)

        self.assertEqual(queued(self.alice), queued(self.bob))

    def test_two_events_never_share_an_id(self):
        self._emit(NoteSaved, self.note, actor=self.alice)
        self._emit(NoteSaved, self.note, actor=self.alice)

        first, second = queued(self.bob)
        self.assertNotEqual(first["id"], second["id"])

    def test_a_type_can_leave_its_actor_out(self):
        self._emit(NoteSavedQuietly, self.note, actor=self.alice)

        self.assertEqual(queued(self.alice), [])
        self.assertEqual(len(queued(self.bob)), 1)

    def test_what_the_server_did_by_itself_has_no_actor(self):
        self._emit(NoteSavedQuietly, self.note)

        self.assertIsNone(queued(self.alice)[0]["actor"])
        self.assertIsNone(queued(self.alice)[0]["data"]["saved_by"])
        self.assertEqual(len(queued(self.bob)), 1)

    def test_naming_recipients_overrides_the_type(self):
        self._emit(NoteSaved, self.note, actor=self.alice, to=self.carol)
        self.assertEqual(len(queued(self.carol)), 1)
        self.assertEqual(queued(self.bob), [])

        self._emit(NoteSaved, self.note, to=[self.bob.pk, self.carol])
        self.assertEqual(len(queued(self.bob)), 1)
        self.assertEqual(len(queued(self.carol)), 2)

    def test_nobody_to_tell_builds_nothing(self):
        note = {**self.note, "readers": []}
        with patch.object(events, "describe") as describe:
            self._emit(NoteSaved, note, actor=self.alice)
        describe.assert_not_called()

    def test_nothing_goes_out_before_the_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            emit(NoteSaved, self.note, actor=self.alice)
            self.assertEqual(queued(self.bob), [])
        self.assertEqual(len(queued(self.bob)), 1)

    def test_a_write_rolled_back_announces_nothing(self):
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    emit(NoteSaved, self.note, actor=self.alice)
                    raise RuntimeError("the write failed")
            except RuntimeError:
                pass
        self.assertEqual(queued(self.bob), [])

    def test_the_event_tells_what_is_there_at_the_commit(self):
        """A reader refreshing on it reads the same state."""
        with self.captureOnCommitCallbacks(execute=True):
            emit(NoteSaved, self.note, actor=self.alice)
            self.note["title"] = "Minutes, final"
        self.assertEqual(queued(self.bob)[0]["data"]["title"], "Minutes, final")

    def test_a_failed_announcement_leaves_the_write_alone(self):
        with (
            patch.object(events, "push_event", side_effect=RuntimeError("down")),
            # The test runner logs what the database wrapper would.
            self.assertLogs("django.test", level="ERROR"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            emit(NoteSaved, self.note, actor=self.alice)

    def test_an_event_marks_its_stream_dirty_unless_ephemeral(self):
        with patch.object(get_hub(), "publish") as publish:
            self._emit(NoteSaved, self.note, to=self.bob)
            self._emit(CursorMoved, self.note, to=self.bob)

        self.assertEqual(
            [call.kwargs["dirty"] for call in publish.call_args_list], [True, False]
        )

    def test_a_type_says_how_long_it_is_worth_telling(self):
        self._emit(NoteSaved, self.note, to=self.bob)
        self._emit(CursorMoved, self.note, to=self.bob)

        later = time.time() + 11
        with patch("workspace.core.sse_registry.time.time", return_value=later):
            told = [event["type"] for event in queued(self.bob)]

        self.assertEqual(told, [NoteSaved.type])

    def test_the_latest_news_of_a_thing_replaces_the_earlier_ones(self):
        for progress in (0.1, 0.5):
            self._emit(
                NoteProgressed,
                {"uuid": "x-1", "progress": progress, "owner": self.alice.pk},
            )
        self._emit(
            NoteProgressed, {"uuid": "x-2", "progress": 0.2, "owner": self.alice.pk}
        )

        self.assertEqual(
            [(e["data"]["uuid"], e["data"]["progress"]) for e in queued(self.alice)],
            [("x-1", 0.5), ("x-2", 0.2)],
        )
        # Collapsed when read: the log itself holds the three.
        self.assertEqual(len(get_event_log().read(self.alice.pk)), 3)


class EnvelopeTests(TestCase):
    def test_a_value_the_stream_recounts_takes_the_same_shape(self):
        event = envelope(NoteProgressed, {"count": 3})

        self.assertEqual(event["type"], "notes.export.progressed")
        self.assertEqual(event["source"], "/notes")
        self.assertIsNone(event["actor"])
        self.assertIsNone(event["subject"])
        self.assertEqual(event["data"], {"count": 3})


class EventRegistryTests(TestCase):
    def test_a_type_is_found_by_name_and_by_stream(self):
        registry = EventRegistry()
        registry.register(NoteSaved, NoteProgressed)

        self.assertIs(registry.get("notes.note.saved"), NoteSaved)
        self.assertIsNone(registry.get("notes.note.lost"))
        self.assertEqual(
            registry.types_of(STREAM),
            {"notes.note.saved", "notes.export.progressed"},
        )
        self.assertEqual(registry.types_of("notes"), frozenset())

    def test_a_stream_is_its_module_unless_the_type_names_one(self):
        class Plain(Event):
            type = "notes.note.opened"

        self.assertEqual(Plain.stream_slug(), "notes")
        self.assertEqual(NoteSaved.stream_slug(), STREAM)

    def test_registering_a_class_twice_is_fine(self):
        registry = EventRegistry()
        registry.register(NoteSaved)
        registry.register(NoteSaved)
        self.assertEqual(registry.all(), [NoteSaved])

    def test_two_classes_cannot_share_a_type(self):
        class Impostor(Event):
            type = NoteSaved.type

        registry = EventRegistry()
        registry.register(NoteSaved)
        with self.assertRaises(ValueError):
            registry.register(Impostor)

    def test_a_module_registers_the_events_it_defines(self):
        """Not the base classes it shares fields through, nor what it imports."""
        from workspace.chat import events as chat_events

        registry = EventRegistry()
        registry.register_module(chat_events)

        registered = set(registry.all())
        self.assertIn(chat_events.MessageCreated, registered)
        self.assertNotIn(Event, registered)
        self.assertTrue(
            all(cls.__module__ == chat_events.__name__ for cls in registered)
        )
        self.assertTrue(all("type" in vars(cls) for cls in registered))
