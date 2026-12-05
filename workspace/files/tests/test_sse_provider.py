from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase

from workspace.core.events import emit
from workspace.core.tests.streams import OpenStream
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.events import FileCreated, FileUpdated, LockReleased
from workspace.files.services import tree
from workspace.files.sse_provider import SLUG
from workspace.users.serializers import UserSummarySerializer

User = get_user_model()


class FilesStreamTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.file = tree.create_file(
            self.owner, "a.txt", None, content=ContentFile(b"a")
        )

    def _emit(self, *args, **kwargs):
        # Held: what follows a file (its pipeline) announces events of its own.
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            emit(*args, **kwargs)

    def test_event_reaches_the_owner_once(self):
        stream = OpenStream(self.owner, SLUG)
        self._emit(FileCreated, self.file, actor=self.owner)

        stream.wake()

        ((_slug, event, position),) = stream.sent
        self.assertEqual(event["type"], "files.file.created")
        self.assertEqual(event["subject"], str(self.file.uuid))
        self.assertEqual(event["data"]["uuid"], str(self.file.uuid))
        self.assertEqual(event["data"]["actor"], UserSummarySerializer(self.owner).data)
        self.assertEqual(event["actor"], UserSummarySerializer(self.owner).data)
        self.assertEqual(position, stream.cursor)
        self.assertEqual(stream.wake(), [])

    def test_an_event_about_what_belongs_to_a_file_names_the_file(self):
        """A lock has no identifier of its own: the event carries ``file``,
        where one about the file itself carries ``uuid``."""
        stream = OpenStream(self.owner, SLUG)
        self._emit(LockReleased, self.file, actor=self.other)

        stream.wake()

        ((_slug, event, _position),) = stream.sent
        self.assertEqual(event["type"], "files.lock.released")
        self.assertEqual(event["data"]["file"], str(self.file.uuid))
        self.assertNotIn("uuid", event["data"])
        self.assertIsNone(event["subject"])

    def test_every_open_stream_of_the_owner_receives_the_event(self):
        """Two tabs used to race for it; the first drain emptied the mailbox."""
        first_tab = OpenStream(self.owner, SLUG)
        second_tab = OpenStream(self.owner, SLUG)
        self._emit(FileCreated, self.file, actor=self.owner)

        self.assertEqual(len(first_tab.wake()), 1)
        self.assertEqual(len(second_tab.wake()), 1)

    def test_a_reconnecting_stream_replays_what_it_missed(self):
        """Nothing else has to be pushed for the backlog to come out."""
        self._emit(FileCreated, self.file, actor=self.owner)
        left_at = OpenStream(self.owner, SLUG).cursor
        self._emit(LockReleased, self.file, actor=self.other)

        resumed = OpenStream(self.owner, SLUG, cursor=left_at)

        self.assertEqual(
            [name for name, _data in resumed.open()], ["files.lock.released"]
        )

    def test_a_look_without_a_notification_still_reads_the_log(self):
        """A notification that got lost must not wait for the next one."""
        stream = OpenStream(self.owner, SLUG)
        self._emit(FileCreated, self.file, actor=self.owner)
        self.assertEqual(len(stream.tick()), 1)

    def test_the_user_who_saved_and_strangers_get_nothing(self):
        owner_stream = OpenStream(self.owner, SLUG)
        other_stream = OpenStream(self.other, SLUG)
        self._emit(FileUpdated, self.file, actor=self.owner)
        self.assertEqual(owner_stream.wake(), [])
        self.assertEqual(other_stream.wake(), [])

    def test_a_save_by_someone_else_reaches_the_owner(self):
        owner_stream = OpenStream(self.owner, SLUG)
        self._emit(FileUpdated, self.file, actor=self.other)

        ((name, data),) = owner_stream.wake()
        self.assertEqual(name, "files.file.updated")
        self.assertEqual(data["uuid"], str(self.file.uuid))
