"""A bot at work, as the stream shows it: its tools, and the replies under way."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from workspace.ai.events import (
    STREAM,
    GenerationFinished,
    GenerationProgressed,
    GenerationStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from workspace.ai.models import AITask, BotProfile
from workspace.ai.services import stream_steps
from workspace.ai.services.ai_task import close_task
from workspace.ai.services.chat_generations import announce_finished, announce_started
from workspace.ai.sse_provider import GENERATING_HEARTBEAT_SECONDS
from workspace.chat.models import Conversation, ConversationMember
from workspace.core.events import emit
from workspace.core.sse_hub import get_hub
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.streams import OpenStream
from workspace.users.serializers import UserSummarySerializer

from .agents import call, reply

User = get_user_model()

TOOL_CALL_STARTED = ToolCallStarted.type
TOOL_CALL_FINISHED = ToolCallFinished.type
GENERATION_STARTED = GenerationStarted.type
GENERATION_FINISHED = GenerationFinished.type
GENERATION_PROGRESSED = GenerationProgressed.type

CONVERSATION = str(uuid.uuid4())


def make_tool_call(name="search_web", arguments='{"query": "meteo paris"}'):
    return call(name, arguments, "call_1")


def told(user_id):
    """``(type, data)`` of every event queued for *user_id* on the bot stream."""
    entries, _position = read_user_events(STREAM, user_id)
    return [(event["type"], event["data"]) for _position, event in entries]


def open_stream(user, cursor=None):
    """The bot stream of *user*, and what it opens with."""
    stream = OpenStream(user, STREAM, cursor=cursor)
    return stream, stream.open()


class StepRecipientsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(
            username="alice", email="a@test.com", password="pw"
        )
        self.bob = User.objects.create_user(
            username="bob", email="b@test.com", password="pw"
        )
        self.bot = User.objects.create_user(
            username="bot", email="bot@test.com", password="pw"
        )
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.GROUP, created_by=self.alice
        )
        for user in (self.alice, self.bob, self.bot):
            ConversationMember.objects.create(conversation=self.conversation, user=user)

    def tearDown(self):
        cache.clear()

    def test_returns_active_members_without_the_bot(self):
        recipients = stream_steps.step_recipients(self.conversation.pk, self.bot)
        self.assertEqual(set(recipients), {self.alice.id, self.bob.id})

    def test_excludes_members_who_left(self):
        ConversationMember.objects.filter(
            conversation=self.conversation, user=self.bob
        ).update(left_at=timezone.now())
        recipients = stream_steps.step_recipients(self.conversation.pk, self.bot)
        self.assertEqual(set(recipients), {self.alice.id})


class StepTestCase(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _started(self, recipient_ids, tool_call=None, conversation=CONVERSATION):
        with self.captureOnCommitCallbacks(execute=True):
            stream_steps.notify_tool_step(
                recipient_ids, conversation, tool_call or make_tool_call()
            )

    def _done(self, recipient_ids, tool_call=None, conversation=CONVERSATION):
        with self.captureOnCommitCallbacks(execute=True):
            stream_steps.notify_tool_step_done(
                recipient_ids, conversation, tool_call or make_tool_call()
            )


class NotifyToolStepTests(StepTestCase):
    def test_tells_each_recipient_and_wakes_their_stream(self):
        with patch.object(get_hub(), "publish") as publish:
            self._started([1, 2])

        for user_id in (1, 2):
            # The facts of the call and nothing drawn: a page makes the row.
            self.assertEqual(
                told(user_id),
                [
                    (
                        TOOL_CALL_STARTED,
                        {
                            "uuid": "call_1",
                            "conversation": CONVERSATION,
                            "tool": "search_web",
                            "arguments": make_tool_call().args_as_json_str(),
                        },
                    )
                ],
            )
        # Nothing changed in the database: the streams wake clean.
        publish.assert_called_once_with(STREAM, [1, 2], dirty=False)

    def test_a_conversation_named_by_its_row_key_is_told_as_text(self):
        conversation = uuid.uuid4()

        self._started([1], conversation=conversation)

        ((_type, step),) = told(1)
        self.assertEqual(step["conversation"], str(conversation))

    def test_step_names_the_call_it_announces(self):
        # The row it opens is ended by call id, not by position: a round's
        # independent calls run together and finish in any order.
        self._started([1])

        ((_type, step),) = told(1)

        self.assertEqual(step["uuid"], "call_1")

    def test_no_recipients_is_a_noop(self):
        with patch.object(stream_steps, "emit") as mock_emit:
            stream_steps.notify_tool_step([], CONVERSATION, make_tool_call())
        mock_emit.assert_not_called()

    def test_never_raises_on_a_stream_that_cannot_be_woken(self):
        with (
            patch.object(get_hub(), "publish", side_effect=RuntimeError("redis down")),
            # The test runner logs what the database wrapper would.
            self.assertLogs("django.test", level="ERROR"),
        ):
            self._started([1])

    def test_never_raises_on_a_call_that_cannot_be_read(self):
        unreadable = make_tool_call()
        with (
            patch.object(
                type(unreadable),
                "args_as_json_str",
                side_effect=RuntimeError("arguments broken"),
            ),
            self.assertLogs("workspace.ai.services.stream_steps", level="ERROR"),
        ):
            self._started([1], unreadable)

        self.assertEqual(told(1), [])


class NotifyToolStepDoneTests(StepTestCase):
    def test_tells_each_recipient_and_wakes_their_stream(self):
        with patch.object(get_hub(), "publish") as publish:
            self._done([1, 2])

        for user_id in (1, 2):
            # The row is already on screen, so ending
            # it names it - there is nothing to render again.
            self.assertEqual(
                told(user_id),
                [
                    (
                        TOOL_CALL_FINISHED,
                        {
                            "uuid": "call_1",
                            "conversation": CONVERSATION,
                            "outcome": "done",
                        },
                    )
                ],
            )
        publish.assert_called_once_with(STREAM, [1, 2], dirty=False)

    def test_a_call_opens_then_closes_one_row(self):
        tool_call = make_tool_call()
        self._started([1], tool_call)
        self._done([1], tool_call)

        out = told(1)

        self.assertEqual([data["uuid"] for _type, data in out], ["call_1", "call_1"])
        self.assertEqual(
            [event_type for event_type, _data in out],
            [TOOL_CALL_STARTED, TOOL_CALL_FINISHED],
        )

    def test_no_recipients_is_a_noop(self):
        with patch.object(stream_steps, "emit") as mock_emit:
            stream_steps.notify_tool_step_done([], CONVERSATION, make_tool_call())
        mock_emit.assert_not_called()

    def test_never_raises_on_a_stream_that_cannot_be_woken(self):
        with (
            patch.object(get_hub(), "publish", side_effect=RuntimeError("redis down")),
            self.assertLogs("django.test", level="ERROR"),
        ):
            self._done([1])


class NotifyRoundTests(StepTestCase):
    started = datetime(2026, 12, 5, 17, 20, 3, tzinfo=UTC)

    def _round(self, recipient_ids, response, round_number=3):
        with self.captureOnCommitCallbacks(execute=True):
            stream_steps.notify_round(
                recipient_ids, CONVERSATION, round_number, self.started, response
            )

    def test_tells_each_recipient_how_far_the_reply_has_come(self):
        with patch.object(get_hub(), "publish") as publish:
            self._round(
                [1, 2],
                reply("Checking the docs.", make_tool_call(), thinking="Need docs."),
            )

        for user_id in (1, 2):
            self.assertEqual(
                told(user_id),
                [
                    (
                        GENERATION_PROGRESSED,
                        {
                            "conversation": CONVERSATION,
                            "round": 3,
                            "started": "2026-12-05T17:20:03Z",
                            "text": "Checking the docs.",
                            "thinking": "Need docs.",
                        },
                    )
                ],
            )
        publish.assert_called_once_with(STREAM, [1, 2], dirty=False)

    def test_a_long_reasoning_is_cut_to_what_it_ends_on(self):
        thinking = "First I looked at everything. " * 40 + "Now read the changelog."

        self._round([1], reply("", make_tool_call(), thinking=thinking))

        ((_type, data),) = told(1)
        self.assertLessEqual(len(data["thinking"]), stream_steps.STATUS_MAX_CHARS)
        self.assertTrue(data["thinking"].startswith("…"))
        self.assertTrue(data["thinking"].endswith("Now read the changelog."))

    def test_a_long_text_is_cut_to_how_it_starts(self):
        text = "I will compare both offers. " + "Details. " * 80

        self._round([1], reply(text, make_tool_call()))

        ((_type, data),) = told(1)
        self.assertLessEqual(len(data["text"]), stream_steps.STATUS_MAX_CHARS)
        self.assertTrue(data["text"].startswith("I will compare both offers."))

    def test_a_round_asked_for_in_silence_still_counts(self):
        self._round([1], reply("", make_tool_call()))

        ((_type, data),) = told(1)
        self.assertEqual((data["round"], data["text"], data["thinking"]), (3, "", ""))

    def test_no_recipients_is_a_noop(self):
        with patch.object(stream_steps, "emit") as mock_emit:
            stream_steps.notify_round([], CONVERSATION, 1, self.started, reply("x"))
        mock_emit.assert_not_called()

    def test_never_raises_on_a_stream_that_cannot_be_woken(self):
        with (
            patch.object(get_hub(), "publish", side_effect=RuntimeError("redis down")),
            self.assertLogs("django.test", level="ERROR"),
        ):
            self._round([1], reply("", make_tool_call()))


class ParallelCompletionTests(TransactionTestCase):
    """Outside a test's transaction, which a thread's connection cannot share."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_completions_reported_from_several_threads_are_all_queued(self):
        """Parallel calls report their end from their own thread.

        A thread holds no transaction, so its report goes out at once, and
        each takes a place of its own in the mailbox: one lost would leave
        its row spinning until the reply lands.
        """
        calls = [call("search_web", "{}", f"call_{index}") for index in range(8)]
        start = threading.Barrier(len(calls), timeout=10)

        def report(tool_call):
            try:
                start.wait()
                stream_steps.notify_tool_step_done([1], CONVERSATION, tool_call)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            list(pool.map(report, calls))

        self.assertEqual(
            sorted(data["uuid"] for _type, data in told(1)),
            sorted(tool_call.tool_call_id for tool_call in calls),
        )


class StreamTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="carol", email="c@test.com", password="pw"
        )
        self.bot = User.objects.create_user(
            username="bot5", email="b5@test.com", password="pw"
        )
        BotProfile.objects.create(user=self.bot)

    def tearDown(self):
        cache.clear()

    def _conversation(self, member=True, creator=None):
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=creator or self.user
        )
        if member:
            ConversationMember.objects.create(conversation=conversation, user=self.user)
        ConversationMember.objects.create(conversation=conversation, user=self.bot)
        return conversation

    def _start_generation(self, conversation, started_at=None):
        """A bot response under way in *conversation*, as the task leaves it."""
        return AITask.objects.create(
            owner=self.bot,
            task_type=AITask.TaskType.CHAT,
            status=AITask.Status.RUNNING,
            started_at=started_at or timezone.now(),
            input_data={"conversation_id": str(conversation.pk)},
        )

    def _step(self, conversation, tool="search_web", call_id="c1"):
        with self.captureOnCommitCallbacks(execute=True):
            emit(
                ToolCallStarted,
                {
                    "uuid": call_id,
                    "conversation": str(conversation),
                    "tool": tool,
                    "arguments": "",
                },
                to=self.user,
            )

    def _round(self, conversation, round_number):
        with self.captureOnCommitCallbacks(execute=True):
            stream_steps.notify_round(
                [self.user.id],
                conversation,
                round_number,
                timezone.now(),
                reply("", make_tool_call()),
            )


class GenerationAnnouncementTests(StreamTestCase):
    """The start and the end of a reply, told to the people of its conversation."""

    def setUp(self):
        super().setUp()
        self.reader = User.objects.create_user(username="reader", password="pw")
        self.left = User.objects.create_user(username="left", password="pw")
        self.stranger = User.objects.create_user(username="stranger", password="pw")
        self.conversation = self._conversation()
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.reader
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.left, left_at=timezone.now()
        )
        self.about_it = {"conversation": str(self.conversation.pk)}
        self.its_end = {**self.about_it, "message": None}

    def _announce(self, announce, ai_task):
        with self.captureOnCommitCallbacks(execute=True):
            announce(ai_task)

    def test_a_start_is_told_to_the_people_of_the_conversation(self):
        task = self._start_generation(self.conversation)

        self._announce(announce_started, task)

        for user in (self.user, self.reader):
            self.assertEqual(told(user.pk), [(GENERATION_STARTED, self.about_it)])
        # A bot reads no stream, and neither does someone who left.
        for user in (self.bot, self.left, self.stranger):
            self.assertEqual(told(user.pk), [])

    def test_the_bot_is_the_actor(self):
        task = self._start_generation(self.conversation)

        self._announce(announce_started, task)

        entries, _position = read_user_events(STREAM, self.user.pk)
        ((_position, event),) = entries
        self.assertEqual(event["actor"], dict(UserSummarySerializer(self.bot).data))
        self.assertIsNone(event["subject"])

    def test_a_task_outside_a_conversation_announces_nothing(self):
        task = AITask.objects.create(
            owner=self.bot, task_type=AITask.TaskType.CHAT, input_data={}
        )

        self._announce(announce_started, task)
        self._announce(announce_finished, task)

        self.assertEqual(told(self.user.pk), [])

    def test_closing_the_reply_tells_its_end(self):
        task = self._start_generation(self.conversation)

        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(close_task(task, AITask.Status.COMPLETED))

        for user in (self.user, self.reader):
            self.assertEqual(told(user.pk), [(GENERATION_FINISHED, self.its_end)])

    def test_an_end_names_the_message_that_was_answered(self):
        """The end of a reply can reach a page after its next question."""
        asked = str(uuid.uuid4())
        task = self._start_generation(self.conversation)
        task.input_data["message_id"] = asked
        task.save(update_fields=["input_data"])

        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        self.assertEqual(
            told(self.user.pk),
            [(GENERATION_FINISHED, {**self.about_it, "message": asked})],
        )

    def test_an_end_is_held_back_while_another_reply_is_under_way(self):
        first = self._start_generation(self.conversation)
        second = self._start_generation(self.conversation)

        with self.captureOnCommitCallbacks(execute=True):
            close_task(first, AITask.Status.COMPLETED)
        self.assertEqual(told(self.user.pk), [])

        with self.captureOnCommitCallbacks(execute=True):
            close_task(second, AITask.Status.FAILED)
        self.assertEqual(told(self.user.pk), [(GENERATION_FINISHED, self.its_end)])

    def test_a_reply_already_closed_tells_no_second_end(self):
        task = self._start_generation(self.conversation)
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.FAILED, error="Cancelled by user")
            self.assertFalse(close_task(task, AITask.Status.COMPLETED))

        self.assertEqual(told(self.user.pk), [(GENERATION_FINISHED, self.its_end)])

    def test_a_task_that_is_no_reply_tells_no_end(self):
        task = AITask.objects.create(
            owner=self.user,
            task_type=AITask.TaskType.SUMMARIZE,
            status=AITask.Status.RUNNING,
            input_data={"conversation_id": str(self.conversation.pk)},
        )

        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        self.assertEqual(told(self.user.pk), [])


class AIStreamSSEProviderTests(StreamTestCase):
    def test_a_stream_opening_with_nothing_under_way_says_nothing(self):
        # A page that held an indicator up while its stream was closed lowers
        # it by itself once it has heard nothing of the reply for a while.
        _stream, events = open_stream(self.user)
        self.assertEqual(events, [])

    def test_a_fresh_connection_learns_which_conversations_are_generating(self):
        # A reload lands with no state: without this the bubble stays down
        # until the next tool, which is a minute away on an image.
        conversation = self._conversation()
        self._start_generation(conversation)

        _stream, events = open_stream(self.user)

        self.assertEqual(
            events, [(GENERATION_STARTED, {"conversation": str(conversation.pk)})]
        )

    def test_generations_in_other_peoples_conversations_are_not_announced(self):
        stranger = User.objects.create_user(
            username="mallory", email="m@test.com", password="pw"
        )
        conversation = self._conversation(member=False, creator=stranger)
        self._start_generation(conversation)

        self.assertEqual(open_stream(self.user)[1], [])

    def test_a_finished_generation_is_not_announced(self):
        # The response landed while the user was away: the connection they
        # reopen on resume must not raise the indicator again.
        conversation = self._conversation()
        task = self._start_generation(conversation)
        task.status = AITask.Status.COMPLETED
        task.save(update_fields=["status"])

        self.assertEqual(open_stream(self.user)[1], [])

    def test_queued_steps_are_replayed_for_a_running_generation(self):
        conversation = self._conversation()
        self._start_generation(conversation)
        self._step(conversation.pk)

        stream, events = open_stream(self.user)

        self.assertEqual(
            [event_type for event_type, _data in events],
            [GENERATION_STARTED, TOOL_CALL_STARTED],
        )
        self.assertEqual(events[1][1]["tool"], "search_web")
        # The stream stands at the end of the log: the step shown again is no
        # place to resume from, and the first look does not send it twice.
        self.assertEqual(
            {position for _slug, _event, position in stream.sent}, {stream.cursor}
        )
        self.assertEqual(stream.tick(), [])

    def test_steps_of_a_finished_generation_are_not_replayed(self):
        # The mailbox outlives a generation by its TTL. Replaying those would
        # resurrect a bubble for work that is already done.
        running = self._conversation()
        done = self._conversation()
        self._start_generation(running)
        self._step(done.pk, tool="stale")

        _stream, events = open_stream(self.user)

        self.assertEqual(
            events, [(GENERATION_STARTED, {"conversation": str(running.pk)})]
        )

    def test_steps_older_than_the_replay_window_are_not_replayed(self):
        conversation = self._conversation()
        self._start_generation(conversation)
        long_ago = timezone.now() - timedelta(
            seconds=stream_steps.STEP_REPLAY_SECONDS + 1
        )
        with patch("workspace.core.events.timezone.now", return_value=long_ago):
            self._step(conversation.pk, tool="old", call_id="c0")
        self._step(conversation.pk, tool="recent", call_id="c1")

        _stream, events = open_stream(self.user)

        self.assertEqual([data.get("tool") for _type, data in events], [None, "recent"])

    def test_the_latest_round_is_replayed_however_old_its_steps_are(self):
        # A round of slow tools outlasts the steps' window, and its status
        # line is all a page arriving then has to show.
        conversation = self._conversation()
        self._start_generation(
            conversation, started_at=timezone.now() - timedelta(hours=1)
        )
        long_ago = timezone.now() - timedelta(
            seconds=stream_steps.STEP_REPLAY_SECONDS + 1
        )
        with patch("workspace.core.events.timezone.now", return_value=long_ago):
            self._round(conversation.pk, 1)
            self._round(conversation.pk, 2)
        self._step(conversation.pk, tool="recent", call_id="c1")

        _stream, events = open_stream(self.user)

        self.assertEqual(
            [(event_type, data.get("round")) for event_type, data in events],
            [
                (GENERATION_STARTED, None),
                (GENERATION_PROGRESSED, 2),
                (TOOL_CALL_STARTED, None),
            ],
        )

    def test_the_work_of_an_earlier_reply_is_not_replayed_for_the_next(self):
        # A second reply was queued behind the first, so the first ended
        # without announcing it: the log still holds its last round and
        # steps when the second has not reached its first round yet.
        conversation = self._conversation()
        earlier = self._start_generation(
            conversation, started_at=timezone.now() - timedelta(seconds=30)
        )
        ten_seconds_ago = timezone.now() - timedelta(seconds=10)
        with patch("workspace.core.events.timezone.now", return_value=ten_seconds_ago):
            self._round(conversation.pk, 7)
            self._step(conversation.pk, tool="earlier", call_id="c0")
        close_task(earlier, AITask.Status.COMPLETED)
        self._start_generation(conversation)

        _stream, events = open_stream(self.user)

        self.assertEqual(
            events, [(GENERATION_STARTED, {"conversation": str(conversation.pk)})]
        )

    def test_nothing_is_replayed_while_the_next_reply_waits_in_the_queue(self):
        # The second reply was queued while the first ran, and the page opens
        # once the first is done but before a worker takes the second.
        conversation = self._conversation()
        earlier = self._start_generation(
            conversation, started_at=timezone.now() - timedelta(seconds=30)
        )
        AITask.objects.create(
            owner=self.bot,
            task_type=AITask.TaskType.CHAT,
            status=AITask.Status.PENDING,
            input_data={"conversation_id": str(conversation.pk)},
        )
        self._round(conversation.pk, 7)
        self._step(conversation.pk, tool="earlier", call_id="c0")
        close_task(earlier, AITask.Status.COMPLETED)

        _stream, events = open_stream(self.user)

        self.assertEqual(
            events, [(GENERATION_STARTED, {"conversation": str(conversation.pk)})]
        )

    def test_rounds_of_a_finished_generation_are_not_replayed(self):
        running = self._conversation()
        done = self._conversation()
        self._start_generation(running)
        self._round(done.pk, 4)

        _stream, events = open_stream(self.user)

        self.assertEqual(
            events, [(GENERATION_STARTED, {"conversation": str(running.pk)})]
        )

    def test_a_resumed_connection_is_handed_only_the_steps_it_missed(self):
        """It says where it stood: what came before is already on its page."""
        conversation = self._conversation()
        self._start_generation(conversation)
        self._step(conversation.pk, tool="seen", call_id="c0")
        seen_at = OpenStream(self.user, STREAM).cursor
        self._step(conversation.pk, tool="missed", call_id="c1")

        stream, events = open_stream(self.user, cursor=seen_at)

        self.assertEqual(
            [(event_type, data.get("tool")) for event_type, data in events],
            [(GENERATION_STARTED, None), (TOOL_CALL_STARTED, "missed")],
        )
        # The start is the stream's own and names where the page stood, the
        # step its own place in the log.
        self.assertEqual(
            [position for _slug, _event, position in stream.sent],
            [seen_at, stream.cursor],
        )

    def test_a_resumed_connection_learns_of_the_end_it_missed(self):
        conversation = self._conversation()
        task = self._start_generation(conversation)
        left_at = OpenStream(self.user, STREAM).cursor
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        _stream, events = open_stream(self.user, cursor=left_at)

        self.assertEqual(
            events,
            [
                (
                    GENERATION_FINISHED,
                    {"conversation": str(conversation.pk), "message": None},
                )
            ],
        )

    def test_every_connection_of_a_user_receives_each_step(self):
        """Two tabs open two SSE connections sharing one per-user mailbox.

        A step is a broadcast, not a work item: reading it on one connection
        must not hide it from the others.
        """
        tab_a, _opening = open_stream(self.user)
        tab_b, _opening = open_stream(self.user)
        self._step(CONVERSATION, tool="1")

        events_a = tab_a.wake(dirty=False)
        events_b = tab_b.wake(dirty=False)

        self.assertEqual([data["tool"] for _type, data in events_a], ["1"])
        self.assertEqual([data["tool"] for _type, data in events_b], ["1"])

    def test_a_step_goes_out_with_the_place_to_resume_from(self):
        stream, _opening = open_stream(self.user)
        self._step(CONVERSATION, tool="search_web")

        events = stream.wake(dirty=False)

        self.assertEqual(
            [(event_type, data["tool"]) for event_type, data in events],
            [(TOOL_CALL_STARTED, "search_web")],
        )
        ((_slug, _event, position),) = stream.sent
        self.assertEqual(position, stream.cursor)
        # The position moved: the same step is not sent again.
        self.assertEqual(stream.tick(), [])

    def test_steps_queued_before_the_connection_are_not_replayed(self):
        self._step(CONVERSATION, tool="old")

        stream, events = open_stream(self.user)

        self.assertEqual(events, [])
        self.assertEqual(stream.tick(), [])


class GeneratingHeartbeatTests(StreamTestCase):
    """A start repeats while its generation runs.

    The chat page lowers its bubble once nothing has kept it alive for three
    minutes. Steps alone did that, so a model composing for longer after its
    last tool - or calling none - lost its bubble while still working.
    """

    def setUp(self):
        super().setUp()
        self.conversation = self._conversation()
        self.clock = 1000.0
        patcher = patch(
            "workspace.ai.sse_provider.time.monotonic", side_effect=lambda: self.clock
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _generations(self, events):
        return [
            (event_type, data["conversation"])
            for event_type, data in events
            if event_type in (GENERATION_STARTED, GENERATION_FINISHED)
        ]

    def _connect(self):
        stream, _opening = open_stream(self.user)
        return stream

    def _started(self):
        return [(GENERATION_STARTED, str(self.conversation.pk))]

    def _finished(self):
        return [(GENERATION_FINISHED, str(self.conversation.pk))]

    def test_a_running_generation_is_announced_again_every_heartbeat(self):
        self._start_generation(self.conversation)
        stream = self._connect()

        for _ in range(5):
            self.clock += GENERATING_HEARTBEAT_SECONDS
            self.assertEqual(self._generations(stream.tick()), self._started())

    def test_nothing_is_announced_between_heartbeats(self):
        self._start_generation(self.conversation)
        stream = self._connect()

        self.clock += GENERATING_HEARTBEAT_SECONDS - 1

        self.assertEqual(stream.tick(), [])

    def test_a_generation_that_ends_silently_is_announced_once_as_over(self):
        # A worker killed at its time limit closes nothing: the stream is
        # what lowers the bubble, and saying so once is enough.
        task = self._start_generation(self.conversation)
        stream = self._connect()
        task.status = AITask.Status.FAILED
        task.save(update_fields=["status"])

        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(self._generations(stream.tick()), self._finished())
        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(stream.tick(), [])

    def test_an_end_told_by_the_service_is_not_told_again(self):
        task = self._start_generation(self.conversation)
        stream = self._connect()
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        self.assertEqual(self._generations(stream.tick()), self._finished())
        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(stream.tick(), [])

    def test_a_start_told_by_the_service_is_ended_when_its_worker_dies(self):
        stream = self._connect()
        task = self._start_generation(self.conversation)
        with self.captureOnCommitCallbacks(execute=True):
            announce_started(task)
        self.assertEqual(self._generations(stream.tick()), self._started())

        task.status = AITask.Status.FAILED
        task.save(update_fields=["status"])
        self.clock += GENERATING_HEARTBEAT_SECONDS

        self.assertEqual(self._generations(stream.tick()), self._finished())

    def test_an_idle_connection_stays_quiet(self):
        stream = self._connect()

        self.clock += GENERATING_HEARTBEAT_SECONDS
        with self.assertNumQueries(1):
            self.assertEqual(stream.tick(), [])

    def test_a_generation_started_after_the_connection_is_announced(self):
        stream = self._connect()
        self._start_generation(self.conversation)

        self.clock += GENERATING_HEARTBEAT_SECONDS

        self.assertEqual(self._generations(stream.tick()), self._started())
