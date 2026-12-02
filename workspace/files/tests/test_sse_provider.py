from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase

from workspace.core.events import emit
from workspace.files.events import FileCreated, FileUpdated, LockReleased
from workspace.files.services import tree
from workspace.files.sse_provider import FilesSSEProvider
from workspace.users.serializers import UserSummarySerializer

User = get_user_model()


class FilesSseMailboxTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")
        self.file = tree.create_file(
            self.owner, "a.txt", None, content=ContentFile(b"a")
        )

    def tearDown(self):
        cache.clear()

    def _emit(self, *args, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            emit(*args, **kwargs)

    def test_event_reaches_the_owner_once(self):
        provider = FilesSSEProvider(self.owner, None)
        self._emit(FileCreated, self.file, actor=self.owner)

        events = provider.poll("dirty")
        self.assertEqual(len(events), 1)
        event, resume_point = events[0]
        self.assertEqual(event["type"], "files.file.created")
        self.assertEqual(event["subject"], str(self.file.uuid))
        self.assertEqual(event["data"]["uuid"], str(self.file.uuid))
        self.assertEqual(event["data"]["actor"], UserSummarySerializer(self.owner).data)
        self.assertEqual(event["actor"], UserSummarySerializer(self.owner).data)
        self.assertEqual(resume_point, "1")
        self.assertEqual(provider.poll("dirty"), [])

    def test_an_event_about_what_belongs_to_a_file_names_the_file(self):
        """A lock has no identifier of its own: the event carries ``file``,
        where one about the file itself carries ``uuid``."""
        provider = FilesSSEProvider(self.owner, None)
        self._emit(LockReleased, self.file, actor=self.other)

        ((event, _resume_point),) = provider.poll("dirty")

        self.assertEqual(event["type"], "files.lock.released")
        self.assertEqual(event["data"]["file"], str(self.file.uuid))
        self.assertNotIn("uuid", event["data"])
        self.assertIsNone(event["subject"])

    def test_every_open_stream_of_the_owner_receives_the_event(self):
        """Two tabs used to race for it; the first drain emptied the mailbox."""
        first_tab = FilesSSEProvider(self.owner, None)
        second_tab = FilesSSEProvider(self.owner, None)
        self._emit(FileCreated, self.file, actor=self.owner)

        self.assertEqual(len(first_tab.poll("dirty")), 1)
        self.assertEqual(len(second_tab.poll("dirty")), 1)

    def test_a_reconnecting_stream_replays_what_it_missed(self):
        """Nothing else has to be pushed for the backlog to come out."""
        self._emit(FileCreated, self.file, actor=self.owner)
        self._emit(LockReleased, self.file, actor=self.other)

        resumed = FilesSSEProvider(self.owner, "1")
        events = resumed.get_initial_events()
        self.assertEqual(
            [event["type"] for event, _resume_point in events], ["files.lock.released"]
        )

    def test_an_idle_poll_still_reads_the_mailbox(self):
        """A push that raced the Pub/Sub subscribe must not wait for the next one."""
        provider = FilesSSEProvider(self.owner, None)
        self._emit(FileCreated, self.file, actor=self.owner)
        self.assertEqual(len(provider.poll(None)), 1)

    def test_the_user_who_saved_and_strangers_get_nothing(self):
        owner_stream = FilesSSEProvider(self.owner, None)
        other_stream = FilesSSEProvider(self.other, None)
        self._emit(FileUpdated, self.file, actor=self.owner)
        self.assertEqual(owner_stream.poll("dirty"), [])
        self.assertEqual(other_stream.poll("dirty"), [])

    def test_a_save_by_someone_else_reaches_the_owner(self):
        owner_stream = FilesSSEProvider(self.owner, None)
        self._emit(FileUpdated, self.file, actor=self.other)

        ((event, _resume_point),) = owner_stream.poll("dirty")
        self.assertEqual(event["type"], "files.file.updated")
        self.assertEqual(event["data"]["uuid"], str(self.file.uuid))
