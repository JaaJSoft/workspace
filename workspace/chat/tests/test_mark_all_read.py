from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    ThreadParticipant,
)
from workspace.chat.services.reading import (
    mark_all_conversations_read,
    mark_conversation_read,
)
from workspace.chat.tests.stream import queue_position, told
from workspace.notifications.models import Notification

User = get_user_model()

URL = "/api/v1/chat/conversations/mark-all-read"


class MarkAllReadSetup:
    def setUp(self):
        cache.clear()
        self.reader = User.objects.create_user(username="reader", password="x")
        self.author = User.objects.create_user(username="author", password="x")
        self.busy = self._conversation(unread=3)
        self.quiet = self._conversation(unread=0)
        self.left = self._conversation(unread=2, left_at=timezone.now())

    def tearDown(self):
        cache.clear()

    def _conversation(self, *, unread, **membership):
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        ConversationMember.objects.create(conversation=conv, user=self.author)
        ConversationMember.objects.create(
            conversation=conv,
            user=self.reader,
            unread_count=unread,
            last_read_at=timezone.now(),
            **membership,
        )
        return conv

    def _badge(self, conv, user=None):
        return ConversationMember.objects.get(
            conversation=conv, user=user or self.reader
        ).unread_count

    def _notification(self, conv, recipient=None):
        return Notification.objects.create(
            recipient=recipient or self.reader,
            origin="chat",
            icon="message-circle",
            title="New message",
            conversation=conv,
        )


class MarkAllConversationsReadTests(MarkAllReadSetup, TestCase):
    def _mark(self):
        with self.captureOnCommitCallbacks(execute=True):
            return mark_all_conversations_read(self.reader)

    def test_every_badge_of_the_reader_is_cleared(self):
        other = self._conversation(unread=5)

        self.assertEqual(self._mark(), 2)

        self.assertEqual(self._badge(self.busy), 0)
        self.assertEqual(self._badge(other), 0)

    def test_a_conversation_left_keeps_its_membership_as_it_was(self):
        self._mark()

        self.assertEqual(self._badge(self.left), 2)

    def test_the_badges_of_the_other_members_are_theirs(self):
        ConversationMember.objects.filter(
            conversation=self.busy, user=self.author
        ).update(unread_count=4)

        self._mark()

        self.assertEqual(self._badge(self.busy, self.author), 4)

    def test_the_unread_replies_of_the_threads_are_cleared_with_the_badges(self):
        root = Message.objects.create(
            conversation=self.quiet, author=self.author, body="root"
        )
        ThreadParticipant.objects.create(
            root_message=root, user=self.reader, unread_count=2
        )

        self._mark()

        self.assertEqual(
            ThreadParticipant.objects.get(root_message=root).unread_count, 0
        )

    def test_the_chat_notifications_of_the_reader_are_read(self):
        mine = self._notification(self.quiet)
        theirs = self._notification(self.busy, recipient=self.author)

        self._mark()

        mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertIsNotNone(mine.read_at)
        self.assertIsNone(theirs.read_at)

    def test_a_read_is_told_of_each_conversation_it_caught_up(self):
        before = queue_position(self.author.pk)

        self._mark()

        self.assertEqual(
            told(self.author.pk, before),
            [("chat.conversation.read", {"uuid": str(self.busy.pk)})],
        )

    def test_nothing_left_unread_tells_nobody(self):
        self._mark()
        before = queue_position(self.author.pk)

        self.assertEqual(self._mark(), 0)

        self.assertEqual(told(self.author.pk, before), [])

    def test_nothing_left_unread_opens_no_transaction(self):
        """On SQLite a transaction takes the write lock as it begins: a read
        with nothing to write would hold every other writer back for nothing.
        Inside a TestCase, it shows as a SAVEPOINT."""
        self._mark()

        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._mark(), 0)

        self.assertEqual(
            [
                q["sql"]
                for q in queries.captured_queries
                if not q["sql"].startswith("SELECT")
            ],
            [],
        )

    def test_a_thread_counter_behind_zero_badges_is_still_cleared(self):
        root = Message.objects.create(
            conversation=self.quiet, author=self.author, body="root"
        )
        self._mark()
        ThreadParticipant.objects.create(
            root_message=root, user=self.reader, unread_count=2
        )

        self._mark()

        self.assertEqual(
            ThreadParticipant.objects.get(root_message=root).unread_count, 0
        )

    def test_a_notification_behind_zero_badges_is_still_read(self):
        self._mark()
        mine = self._notification(self.quiet)

        self._mark()

        mine.refresh_from_db()
        self.assertIsNotNone(mine.read_at)


class MarkAllReadEndpointTests(MarkAllReadSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()

    def test_marking_everything_read_answers_no_content(self):
        self.client.force_authenticate(self.reader)

        resp = self.client.post(URL)

        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        self.assertEqual(self._badge(self.busy), 0)

    def test_it_needs_someone_signed_in(self):
        resp = self.client.post(URL)

        self.assertIn(
            resp.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )
        self.assertEqual(self._badge(self.busy), 3)


class UnreadFilterTests(MarkAllReadSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.reader)

    def _listed(self, has_unread):
        resp = self.client.get("/api/v1/chat/conversations", {"has_unread": has_unread})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return {c["uuid"] for c in resp.json()}

    def test_the_list_narrows_to_the_conversations_with_unread_messages(self):
        self.assertEqual(self._listed("true"), {str(self.busy.pk)})
        self.assertEqual(self._listed("false"), {str(self.quiet.pk)})

    def test_what_another_member_has_not_read_does_not_count(self):
        ConversationMember.objects.filter(
            conversation=self.quiet, user=self.author
        ).update(unread_count=7)

        self.assertEqual(self._listed("true"), {str(self.busy.pk)})

    def test_a_value_that_is_no_boolean_is_refused(self):
        resp = self.client.get("/api/v1/chat/conversations", {"has_unread": "maybe"})

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("has_unread", resp.json())


class LockOrderTests(MarkAllReadSetup, TestCase):
    """A read takes the thread counters before the badges, in the order a
    reply does (posting._thread_delivery): the other way round, the two
    deadlock on PostgreSQL."""

    def _first_updates(self, read):
        with CaptureQueriesContext(connection) as queries:
            read()
        tables = [
            table
            for query in queries.captured_queries
            if query["sql"].startswith("UPDATE")
            for table in ("chat_threadparticipant", "chat_conversationmember")
            if f'UPDATE "{table}"' in query["sql"]
        ]
        return list(dict.fromkeys(tables))

    def test_marking_everything_read(self):
        self.assertEqual(
            self._first_updates(lambda: mark_all_conversations_read(self.reader)),
            ["chat_threadparticipant", "chat_conversationmember"],
        )

    def test_marking_one_conversation_read(self):
        membership = ConversationMember.objects.get(
            conversation=self.busy, user=self.reader
        )
        self.assertEqual(
            self._first_updates(lambda: mark_conversation_read(membership)),
            ["chat_threadparticipant", "chat_conversationmember"],
        )
