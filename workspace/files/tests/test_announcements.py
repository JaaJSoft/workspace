"""What a recorded action announces: the event, who hears it, and when what
follows the file runs."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.common.task_priority import LOW_PRIORITY, NORMAL_PRIORITY
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.subscribers import about, held_subscribers
from workspace.files.events import FileCreated, FileUpdated
from workspace.files.models import File, FileEvent
from workspace.files.services.events import SETTLE_SECONDS, overtaken, record_event
from workspace.files.sse_provider import SLUG

User = get_user_model()

Action = FileEvent.Action


class AnnouncementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user(username="alice", password="pw")
        self.editor = User.objects.create_user(username="bob", password="pw")
        self.file = File.objects.create(
            owner=self.owner, name="doc.txt", node_type=File.NodeType.FILE
        )

    def _record(self, action, *, by=None, **kwargs):
        """The history row, and the subscribers its announcement queued."""
        with held_subscribers() as held, self.captureOnCommitCallbacks(execute=True):
            row = record_event(self.file, by or self.editor, action, **kwargs)
        return row, held

    def _told(self, user):
        entries, _position = read_user_events(SLUG, user.pk)
        return [event for _at, event in entries]

    def test_each_followed_action_is_announced_as_its_own_type(self):
        for action, event_type in (
            (Action.CREATED, "files.file.created"),
            (Action.CONTENT_REPLACED, "files.file.updated"),
            (Action.RENAMED, "files.file.renamed"),
            (Action.MOVED, "files.file.moved"),
            (Action.DELETED, "files.file.trashed"),
            (Action.RESTORED, "files.file.restored"),
        ):
            with self.subTest(action=action):
                _row, held = self._record(action)

                told = self._told(self.owner)[-1]
                self.assertEqual(told["type"], event_type)
                self.assertEqual(told["subject"], str(self.file.pk))
                self.assertEqual(told["actor"]["username"], "bob")
                # The same event for the stream and for the server code.
                self.assertLessEqual({task.event["id"] for task in held}, {told["id"]})

    def test_what_follows_a_file_hears_of_it(self):
        for action in (Action.CREATED, Action.CONTENT_REPLACED, Action.RENAMED):
            with self.subTest(action=action):
                _row, held = self._record(action)

                self.assertTrue(held)

    def test_who_a_file_is_shared_with_only_makes_history(self):
        for action in (Action.SHARED, Action.UNSHARED, Action.LINK_CREATED):
            with self.subTest(action=action):
                row, held = self._record(action)

                self.assertIsNotNone(row)
                self.assertEqual(held, [])
                self.assertEqual(self._told(self.owner), [])

    def test_nothing_is_announced_before_the_commit(self):
        with held_subscribers() as held, self.captureOnCommitCallbacks(execute=True):
            record_event(self.file, self.editor, Action.CREATED)
            self.assertEqual(held, [])
            self.assertEqual(self._told(self.owner), [])
        self.assertTrue(held)

    def test_what_follows_a_file_runs_at_normal_priority(self):
        _row, held = self._record(Action.CREATED)

        self.assertEqual({task.options["priority"] for task in held}, {NORMAL_PRIORITY})
        self.assertFalse(any("countdown" in task.options for task in held))

    def test_a_bulk_event_is_announced_and_followed_at_low_priority(self):
        _row, held = self._record(Action.CREATED, bulk=True)

        (told,) = self._told(self.owner)
        self.assertEqual(told["type"], "files.file.created")
        self.assertTrue(held)
        self.assertEqual({task.options["priority"] for task in held}, {LOW_PRIORITY})

    def test_a_settling_save_is_followed_late(self):
        _row, held = self._record(Action.CONTENT_REPLACED, settle=True)

        self.assertTrue(held)
        self.assertEqual({task.options["countdown"] for task in held}, {SETTLE_SECONDS})

    def test_a_replacement_says_when_it_landed(self):
        row, _held = self._record(Action.CONTENT_REPLACED)

        (told,) = self._told(self.owner)
        self.assertEqual(
            told["data"]["saved_at"],
            row.created_at.isoformat().replace("+00:00", "Z"),
        )

    def test_whoever_replaced_the_content_is_not_told(self):
        self._record(Action.CONTENT_REPLACED, by=self.owner)

        self.assertEqual(self._told(self.owner), [])


class OvertakenTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user(username="alice", password="pw")
        self.file = File.objects.create(
            owner=self.owner, name="doc.txt", node_type=File.NodeType.FILE
        )

    def _replace(self):
        """The event one more replacement of the content announces."""
        with held_subscribers() as held, self.captureOnCommitCallbacks(execute=True):
            record_event(self.file, self.owner, Action.CONTENT_REPLACED)
        return held[0].event

    def test_the_latest_write_is_not_overtaken(self):
        self.assertFalse(overtaken(self._replace()))

    def test_a_write_followed_by_another_is(self):
        """The same person writing again renews the same history row: its time
        is what tells the two writes apart."""
        first = self._replace()
        second = self._replace()

        self.assertEqual(
            FileEvent.objects.filter(action=Action.CONTENT_REPLACED).count(), 1
        )
        self.assertTrue(overtaken(first))
        self.assertFalse(overtaken(second))

    def test_a_write_whose_history_is_gone_is(self):
        event = self._replace()
        FileEvent.objects.all().delete()

        self.assertTrue(overtaken(event))

    def test_an_event_of_another_type_never_is(self):
        self._replace()

        self.assertFalse(overtaken(about(FileCreated, self.file.pk)))

    def test_an_event_that_does_not_say_when_never_is(self):
        self._replace()

        self.assertFalse(overtaken(about(FileUpdated, self.file.pk, saved_at=None)))
