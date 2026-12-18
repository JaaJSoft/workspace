"""Chat writes raced by another connection between their read and their write.

The first writer pauses after its read until the second is seen waiting on a
lock, or has finished. PostgreSQL only: in production SQLite serializes
writers with BEGIN IMMEDIATE and busy_timeout, but the test database is a
shared-cache in-memory one, whose table locks refuse a second connection
instead of making it wait.
"""

import threading
import time
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection, transaction
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from workspace.ai.models import AgentGoal, BotProfile
from workspace.ai.tests.agents import tool_context
from workspace.ai.tool_registry import ToolError
from workspace.ai.tools import AgentGoalToolProvider, CreateAgentGoalParams
from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
    PinnedMessage,
    Reaction,
    ThreadParticipant,
)
from workspace.chat.services.conversations import get_or_create_dm
from workspace.chat.services.deletion import clear_conversation, soft_delete_message
from workspace.chat.services.pins import pin_message
from workspace.chat.services.posting import post_message
from workspace.chat.services.reactions import set_reaction
from workspace.chat.services.reading import mark_conversation_read, read_thread
from workspace.common.tests.races import in_thread
from workspace.notifications.models import Notification

User = get_user_model()

ON_POSTGRES = skipUnless(
    connection.vendor == "postgresql", "row locks and snapshots of PostgreSQL"
)


def _another_connection_waits_on_a_lock():
    with connection.cursor() as cursor:
        # Statistics views are frozen for the transaction unless cleared.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
            " AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
        )
        return bool(cursor.fetchone()[0])


def hold(until, timeout=5):
    """Wait until *until* is set or another connection waits on a lock."""
    deadline = time.monotonic() + timeout
    while not until.is_set() and time.monotonic() < deadline:
        if _another_connection_waits_on_a_lock():
            return
        time.sleep(0.02)


def pause_after(matches, until):
    """An execute wrapper holding the connection after the first statement
    *matches* accepts; ``paused`` is set once it got there."""
    paused = threading.Event()

    def wrapper(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if not paused.is_set() and matches(sql):
            paused.set()
            hold(until)
        return result

    wrapper.paused = paused
    return wrapper


@ON_POSTGRES
class DirectConversationRaceTests(TransactionTestCase):
    def test_two_first_messages_between_a_pair_make_one_conversation(self):
        alice = User.objects.create_user(username="alice", password="pw")
        bob = User.objects.create_user(username="bob", password="pw")
        second_done = threading.Event()
        found = {}

        def is_lookup(sql):
            return '"chat_conversation"' in sql and "FOR UPDATE" not in sql

        wrapper = pause_after(is_lookup, second_done)

        def first():
            with connection.execute_wrapper(wrapper):
                found["first"] = get_or_create_dm(alice, bob)

        thread = in_thread(first)
        self.assertTrue(wrapper.paused.wait(5))
        found["second"] = get_or_create_dm(bob, alice)
        second_done.set()
        thread.join(10)

        self.assertEqual(
            Conversation.objects.filter(kind=Conversation.Kind.DM).count(), 1
        )
        self.assertEqual(found["first"][0].pk, found["second"][0].pk)


@ON_POSTGRES
@mock.patch("workspace.chat.services.posting.notify_new_message")
@mock.patch("workspace.core.events.push_event")
class ClearConversationRaceTests(TransactionTestCase):
    def test_an_attachment_posted_during_a_clear_loses_its_blob_with_its_row(
        self, _stream, _message
    ):
        user = User.objects.create_user(username="clearer", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=user
        )
        ConversationMember.objects.create(conversation=conv, user=user)
        posted, attachments_read = threading.Event(), threading.Event()
        blob = {}

        # The message and its attachment are written but not committed when
        # the clear starts, and commit once it waits or has read attachments.
        def post():
            with transaction.atomic():
                message = post_message(conv, user, "late")
                attachment = MessageAttachment.objects.create(
                    message=message,
                    file=ContentFile(b"late", name="late.txt"),
                    original_name="late.txt",
                    size=4,
                )
                blob["name"] = attachment.file.name
                posted.set()
                hold(attachments_read)

        def is_attachment_read(sql):
            return sql.startswith("SELECT") and '"chat_messageattachment"' in sql

        thread = in_thread(post)
        self.assertTrue(posted.wait(5))

        def wrapper(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if not attachments_read.is_set() and is_attachment_read(sql):
                attachments_read.set()
                thread.join(10)
            return result

        with connection.execute_wrapper(wrapper):
            clear_conversation(conv.pk)
        thread.join(10)

        self.assertFalse(MessageAttachment.objects.exists())
        self.assertFalse(default_storage.exists(blob["name"]))


@ON_POSTGRES
@mock.patch.object(AgentGoal, "MAX_ACTIVE_PER_CONVERSATION", 1)
class ActiveGoalCapRaceTests(TransactionTestCase):
    def test_two_creates_cannot_both_pass_the_cap(self):
        user = User.objects.create_user(username="owner", password="pw")
        bot = User.objects.create_user(username="goalbot", password="pw")
        BotProfile.objects.create(user=bot, created_by=user)
        conv = Conversation.objects.create(kind=Conversation.Kind.DM, created_by=user)
        for member in (user, bot):
            ConversationMember.objects.create(conversation=conv, user=member)
        url = f"/api/v1/chat/conversations/{conv.uuid}/goals"
        second_done = threading.Event()
        answers = []

        def is_count(sql):
            return "COUNT(" in sql and '"ai_agentgoal"' in sql

        wrapper = pause_after(is_count, second_done)

        def create():
            client = APIClient()
            client.force_authenticate(user)
            return client.post(url, {"goal": "Track it"}, format="json").status_code

        def first():
            with connection.execute_wrapper(wrapper):
                answers.append(create())

        thread = in_thread(first)
        self.assertTrue(wrapper.paused.wait(5))
        answers.append(create())
        second_done.set()
        thread.join(10)

        self.assertEqual(sorted(answers), [201, 409])
        self.assertEqual(
            AgentGoal.objects.filter(
                conversation=conv, status=AgentGoal.Status.ACTIVE
            ).count(),
            1,
        )

    def test_the_assistant_tool_waits_on_the_same_cap(self):
        user = User.objects.create_user(username="owner", password="pw")
        bot = User.objects.create_user(username="goalbot", password="pw")
        BotProfile.objects.create(user=bot, created_by=user)
        conv = Conversation.objects.create(kind=Conversation.Kind.DM, created_by=user)
        for member in (user, bot):
            ConversationMember.objects.create(conversation=conv, user=member)
        second_done = threading.Event()
        answers = []

        def is_count(sql):
            return "COUNT(" in sql and '"ai_agentgoal"' in sql

        wrapper = pause_after(is_count, second_done)

        def create_with_the_tool():
            ctx = tool_context(user=user, bot=bot, conversation_id=str(conv.uuid))
            args = CreateAgentGoalParams(
                title="Track it", goal="Track it", first_check_at="2099-01-01T09:00"
            )
            try:
                AgentGoalToolProvider().create_agent_goal(ctx, args)
                answers.append("created")
            except ToolError:
                answers.append("refused")

        def first():
            with connection.execute_wrapper(wrapper):
                create_with_the_tool()

        thread = in_thread(first)
        self.assertTrue(wrapper.paused.wait(5))
        create_with_the_tool()
        second_done.set()
        thread.join(10)

        self.assertEqual(sorted(answers), ["created", "refused"])
        self.assertEqual(
            AgentGoal.objects.filter(
                conversation=conv, status=AgentGoal.Status.ACTIVE
            ).count(),
            1,
        )


@ON_POSTGRES
@mock.patch("workspace.core.events.push_event")
class TombstoneRaceTests(TransactionTestCase):
    """A reaction or a pin checked on a live message, its message deleted
    before the row lands."""

    def setUp(self):
        self.author = User.objects.create_user(username="author", password="pw")
        self.reader = User.objects.create_user(username="reader", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        for user in (self.author, self.reader):
            ConversationMember.objects.create(conversation=conv, user=user)
        self.message = Message.objects.create(
            conversation=conv, author=self.author, body="soon gone"
        )

    def _race(self, hang_off):
        delete_done = threading.Event()

        def is_check(sql):
            return sql.startswith("SELECT") and (
                '"chat_message"' in sql
                or '"chat_reaction"' in sql
                or '"chat_pinnedmessage"' in sql
            )

        wrapper = pause_after(is_check, delete_done)

        def first():
            loaded = Message.objects.get(pk=self.message.pk)
            with connection.execute_wrapper(wrapper):
                hang_off(loaded)

        message = Message.objects.get(pk=self.message.pk)
        thread = in_thread(first)
        self.assertTrue(wrapper.paused.wait(5))
        soft_delete_message(message)
        delete_done.set()
        thread.join(10)

    def test_a_reaction_never_lands_on_a_tombstone(self, _sse):
        self._race(lambda message: set_reaction(message, self.reader, "👍"))
        self.assertFalse(Reaction.objects.filter(message=self.message).exists())

    def test_a_pin_never_lands_on_a_tombstone(self, _sse):
        self._race(lambda message: pin_message(message, self.reader))
        self.assertFalse(PinnedMessage.objects.filter(message=self.message).exists())


@ON_POSTGRES
@mock.patch("workspace.core.events.push_event")
class PinDuringClearTests(TransactionTestCase):
    """A pin holding its message while a clear holds the conversation: the
    two must queue, not deadlock."""

    def test_a_pin_and_a_clear_of_its_conversation_both_finish(self, _sse):
        user = User.objects.create_user(username="pinner", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=user
        )
        ConversationMember.objects.create(conversation=conv, user=user)
        message = Message.objects.create(conversation=conv, author=user, body="hi")
        clear_done = threading.Event()

        def is_message_lock(sql):
            return '"chat_message"' in sql and "FOR UPDATE" in sql

        wrapper = pause_after(is_message_lock, clear_done)

        def pin():
            loaded = Message.objects.get(pk=message.pk)
            with connection.execute_wrapper(wrapper):
                pin_message(loaded, user)

        thread = in_thread(pin)
        self.assertTrue(wrapper.paused.wait(5))
        clear_conversation(conv.pk)
        clear_done.set()
        thread.join(10)

        self.assertFalse(Message.objects.filter(conversation=conv).exists())
        self.assertFalse(PinnedMessage.objects.filter(conversation=conv).exists())


@ON_POSTGRES
@mock.patch("workspace.core.events.push_event")
class PostDuringClearTests(TransactionTestCase):
    """A post holding the members it counted unread while a clear holds the
    conversation: the two must queue, not deadlock."""

    def test_a_post_and_a_clear_of_its_conversation_both_finish(self, _sse):
        author = User.objects.create_user(username="author", password="pw")
        reader = User.objects.create_user(username="reader", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=author
        )
        for user in (author, reader):
            ConversationMember.objects.create(conversation=conv, user=user)
        clear_done = threading.Event()

        def is_unread_count(sql):
            return sql.startswith('UPDATE "chat_conversationmember"')

        wrapper = pause_after(is_unread_count, clear_done)

        def post():
            with connection.execute_wrapper(wrapper):
                post_message(conv, author, "hello")

        thread = in_thread(post)
        self.assertTrue(wrapper.paused.wait(5))
        clear_conversation(conv.pk)
        clear_done.set()
        thread.join(10)

        self.assertFalse(Message.objects.filter(conversation=conv).exists())


@ON_POSTGRES
@mock.patch("workspace.core.events.push_event")
class ThreadReadDuringPostTests(TransactionTestCase):
    """Reading a thread reads the conversation's notification when nothing
    else in it is unread: a message posted between that check and the
    notification's read must keep its notification unread."""

    def test_a_message_posted_while_a_thread_is_read_keeps_its_notification(self, _sse):
        author = User.objects.create_user(username="author", password="pw")
        reader = User.objects.create_user(username="reader", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=author
        )
        for user in (author, reader):
            ConversationMember.objects.create(conversation=conv, user=user)
        root = Message.objects.create(conversation=conv, author=reader, body="root")
        post_done = threading.Event()

        def is_badge_check(sql):
            return sql.startswith("SELECT") and '"chat_conversationmember"' in sql

        wrapper = pause_after(is_badge_check, post_done)

        def read():
            with connection.execute_wrapper(wrapper), transaction.atomic():
                read_thread(root, reader)

        thread = in_thread(read)
        self.assertTrue(wrapper.paused.wait(5))
        post_message(conv, author, "while you read")
        post_done.set()
        thread.join(10)

        self.assertEqual(
            ConversationMember.objects.get(conversation=conv, user=reader).unread_count,
            1,
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=reader, conversation=conv, read_at__isnull=True
            ).exists()
        )

    def test_a_message_posted_while_a_thread_with_replies_is_read_keeps_its_notification(
        self, _sse
    ):
        """The same, when the reader has replies to clear: the read takes its
        transaction at once, and the badge it reads under its lock makes the
        post wait."""
        author = User.objects.create_user(username="author", password="pw")
        reader = User.objects.create_user(username="reader", password="pw")
        conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=author
        )
        ConversationMember.objects.create(conversation=conv, user=author)
        ConversationMember.objects.create(
            conversation=conv, user=reader, unread_count=1
        )
        root = Message.objects.create(conversation=conv, author=reader, body="root")
        ThreadParticipant.objects.create(root_message=root, user=reader, unread_count=1)
        post_done = threading.Event()

        def is_locked_badge_read(sql):
            return (
                sql.startswith("SELECT")
                and '"chat_conversationmember"' in sql
                and "FOR UPDATE" in sql
            )

        wrapper = pause_after(is_locked_badge_read, post_done)

        def read():
            with connection.execute_wrapper(wrapper), transaction.atomic():
                read_thread(root, reader)

        thread = in_thread(read)
        self.assertTrue(wrapper.paused.wait(5))
        post_message(conv, author, "while you read")
        post_done.set()
        thread.join(10)

        self.assertEqual(
            ThreadParticipant.objects.get(root_message=root, user=reader).unread_count,
            0,
        )
        self.assertEqual(
            ConversationMember.objects.get(conversation=conv, user=reader).unread_count,
            1,
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=reader, conversation=conv, read_at__isnull=True
            ).exists()
        )


@ON_POSTGRES
@mock.patch("workspace.core.events.push_event")
class ConversationReadDuringPostTests(TransactionTestCase):
    """Marking a conversation read asks what is left before it opens its
    transaction. A message posted while it asks is read whole or left unread
    whole: its badge and its notification never disagree."""

    def setUp(self):
        self.author = User.objects.create_user(username="author", password="pw")
        self.reader = User.objects.create_user(username="reader", password="pw")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.author
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.author)
        self.membership = ConversationMember.objects.create(
            conversation=self.conv, user=self.reader
        )
        with mock.patch("workspace.core.events.push_event"):
            post_message(self.conv, self.author, "seen")
            mark_conversation_read(self.membership)

    def _read_while_posting(self, pause_on_table):
        post_done = threading.Event()

        def is_question(sql):
            return sql.startswith("SELECT") and f'"{pause_on_table}"' in sql

        wrapper = pause_after(is_question, post_done)

        def read():
            with connection.execute_wrapper(wrapper):
                mark_conversation_read(self.membership)

        thread = in_thread(read)
        self.assertTrue(wrapper.paused.wait(5))
        post_message(self.conv, self.author, "while you read")
        post_done.set()
        thread.join(10)

    def _badge(self):
        return ConversationMember.objects.get(pk=self.membership.pk).unread_count

    def _notification_unread(self):
        return Notification.objects.filter(
            recipient=self.reader, conversation=self.conv, read_at__isnull=True
        ).exists()

    def test_a_message_posted_between_two_questions_is_read_whole(self, _sse):
        self._read_while_posting("chat_conversationmember")

        self.assertEqual(self._badge(), 0)
        self.assertFalse(self._notification_unread())

    def test_a_message_posted_after_the_last_question_is_left_unread_whole(self, _sse):
        self._read_while_posting("notifications_notification")

        self.assertEqual(self._badge(), 1)
        self.assertTrue(self._notification_unread())
