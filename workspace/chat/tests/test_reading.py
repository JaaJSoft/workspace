from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from workspace.chat.models import Conversation, ConversationMember, ThreadParticipant
from workspace.chat.services.deletion import soft_delete_message
from workspace.chat.services.posting import post_message
from workspace.chat.services.reading import mark_conversation_read
from workspace.chat.tests.stream import queue_position, told
from workspace.notifications.models import Notification

User = get_user_model()


def writes(queries):
    """The statements of *queries* that are not a SELECT: inside a TestCase,
    the transaction a read opens shows as a SAVEPOINT."""
    return [
        query["sql"]
        for query in queries.captured_queries
        if not query["sql"].lstrip().startswith("SELECT")
    ]


class MarkConversationReadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="x")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.user
        )
        self.membership = ConversationMember.objects.create(
            conversation=self.conv, user=self.user
        )
        mark_conversation_read(self.membership)

    def test_a_message_arrived_since_the_membership_was_read_is_read_too(self):
        """The view read the membership before a new message bumped its count:
        marking the conversation read still clears that message."""
        stale = ConversationMember.objects.get(pk=self.membership.pk)
        ConversationMember.objects.filter(pk=self.membership.pk).update(unread_count=1)

        mark_conversation_read(stale)

        self.membership.refresh_from_db()
        self.assertEqual(self.membership.unread_count, 0)


class ReadAnnouncementTests(TestCase):
    """A read is told when it catches the reader up, and only then."""

    def setUp(self):
        cache.clear()
        self.reader = User.objects.create_user(username="reader", password="x")
        self.author = User.objects.create_user(username="author", password="x")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        ConversationMember.objects.create(conversation=conv, user=self.author)
        self.membership = ConversationMember.objects.create(
            conversation=conv, user=self.reader, unread_count=2
        )
        self.read = ("chat.conversation.read", {"uuid": str(conv.pk)})

    def tearDown(self):
        cache.clear()

    def _read(self):
        with self.captureOnCommitCallbacks(execute=True):
            mark_conversation_read(self.membership)

    def test_catching_up_is_told_to_the_members(self):
        self._read()

        for user in (self.reader, self.author):
            self.assertEqual(told(user.pk), [self.read])

    def test_opening_a_conversation_already_read_tells_nobody(self):
        """No receipt moves: the author's page would read its list again for
        every member who looks at the conversation."""
        self._read()
        before = queue_position(self.author.pk)

        self._read()

        self.assertEqual(told(self.author.pk, before), [])
        self.assertEqual(told(self.reader.pk, before), [])


class ReadingSetup:
    """A group with a thread the reader takes part in, everything read."""

    def setUp(self):
        cache.clear()
        self.reader = User.objects.create_user(username="reader", password="x")
        self.author = User.objects.create_user(username="author", password="x")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.author
        )
        self.membership = ConversationMember.objects.create(
            conversation=self.conversation, user=self.reader
        )
        self.root = self._post(self.author, "root")
        self._post(self.reader, "my reply", thread=self.root)
        self._post(self.author, "their reply", thread=self.root)
        self._mark_read()
        self.api = APIClient()
        self.api.force_authenticate(self.reader)

    def tearDown(self):
        cache.clear()

    def _post(self, author, body, thread=None):
        fields = {"reply_to": thread, "thread_root": thread} if thread else {}
        with self.captureOnCommitCallbacks(execute=True):
            return post_message(self.conversation, author, body, **fields)

    def _mark_read(self, user=None):
        user = user or self.reader
        membership = ConversationMember.objects.get(
            conversation=self.conversation, user=user
        )
        with self.captureOnCommitCallbacks(execute=True):
            mark_conversation_read(membership)

    def _badge(self, user=None):
        return ConversationMember.objects.get(
            conversation=self.conversation, user=user or self.reader
        ).unread_count

    def _thread_counter(self, user=None):
        return ThreadParticipant.objects.get(
            root_message=self.root, user=user or self.reader
        ).unread_count

    def _unread_notifications(self):
        return Notification.objects.filter(
            recipient=self.reader,
            conversation=self.conversation,
            read_at__isnull=True,
        ).count()

    def _left_unread_notification(self):
        """What a race once left: the badge read, its notification not."""
        Notification.objects.create(
            recipient=self.reader,
            origin="chat",
            title="author",
            conversation=self.conversation,
        )


class ConversationAlreadyReadTests(ReadingSetup, TestCase):
    """Opening a conversation with nothing left to read writes nothing.

    The page marks the conversation read on every message it shows, and on
    SQLite a transaction takes the write lock as it begins: each of these
    reads held every writer of the instance back, to write nothing.
    """

    def _open(self):
        with CaptureQueriesContext(connection) as queries:
            resp = self.api.post(
                f"/api/v1/chat/conversations/{self.conversation.pk}/read"
            )
        self.assertEqual(resp.status_code, 204)
        return writes(queries)

    def test_a_conversation_already_read_opens_no_transaction(self):
        self.assertEqual(self._open(), [])

    def test_a_reply_of_ones_own_leaves_nothing_to_write(self):
        self._post(self.reader, "another reply", thread=self.root)

        self.assertEqual(self._open(), [])

    def test_a_new_message_is_still_read(self):
        self._post(self.author, "news")

        self.assertNotEqual(self._open(), [])
        self.assertEqual(self._badge(), 0)
        self.assertEqual(self._unread_notifications(), 0)

    def test_a_thread_counter_behind_a_zero_badge_is_still_cleared(self):
        ThreadParticipant.objects.filter(user=self.reader).update(unread_count=2)

        self._open()

        self.assertEqual(self._thread_counter(), 0)
        self.assertEqual(self._badge(), 0)

    def test_a_notification_behind_a_zero_badge_is_still_read(self):
        self._left_unread_notification()

        self._open()

        self.assertEqual(self._unread_notifications(), 0)


class JoiningAThreadLateTests(ReadingSetup, TestCase):
    """Reading stamps the threads it reads even when their counters are zero.

    Deleting a reply takes it back from the counter of every participant who
    has not read past it. Someone who joins a thread by replying to it never
    counted its earlier replies, so only the stamp of a read keeps the
    deletion of one of them from taking back a later reply instead.
    """

    def setUp(self):
        super().setUp()
        self.late = User.objects.create_user(username="late", password="x")
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.late
        )

    def test_an_earlier_reply_deleted_cannot_take_back_a_later_one(self):
        earlier = self._post(self.author, "before you came", thread=self.root)
        self._mark_read(self.late)
        self._post(self.late, "count me in", thread=self.root)
        self._mark_read(self.late)
        self._post(self.author, "for you", thread=self.root)

        with self.captureOnCommitCallbacks(execute=True):
            soft_delete_message(earlier, actor=self.author)

        self.assertEqual(self._thread_counter(self.late), 1)
        self.assertEqual(self._badge(self.late), 1)


class ThreadAlreadyReadTests(ReadingSetup, TestCase):
    """Opening a thread with nothing left to read writes nothing."""

    def _open(self):
        with CaptureQueriesContext(connection) as queries:
            resp = self.api.post(f"/api/v1/chat/threads/{self.root.pk}/read")
        self.assertEqual(resp.status_code, 204)
        return writes(queries)

    def test_a_thread_already_read_opens_no_transaction(self):
        self.assertEqual(self._open(), [])

    def test_a_notification_standing_for_other_messages_is_left_as_it_is(self):
        self._post(self.author, "elsewhere in the conversation")

        self.assertEqual(self._open(), [])
        self.assertEqual(self._badge(), 1)
        self.assertEqual(self._unread_notifications(), 1)

    def test_a_new_reply_is_still_read(self):
        self._post(self.author, "one more", thread=self.root)

        self.assertNotEqual(self._open(), [])
        self.assertEqual(self._thread_counter(), 0)
        self.assertEqual(self._badge(), 0)

    def test_a_notification_behind_a_zero_badge_is_still_read(self):
        self._left_unread_notification()

        self._open()

        self.assertEqual(self._unread_notifications(), 0)
