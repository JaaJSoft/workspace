"""A bot at work, as the stream shows it: its tools, and the replies under way."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from workspace.ai.events import (
    STREAM,
    GenerationFinished,
    GenerationStarted,
    ToolCallFinished,
    ToolCallStarted,
)
from workspace.ai.models import AITask, BotProfile
from workspace.ai.services import stream_steps
from workspace.ai.services.ai_task import close_task
from workspace.ai.services.chat_generations import announce_finished, announce_started
from workspace.ai.sse_provider import GENERATING_HEARTBEAT_SECONDS, AIStreamSSEProvider
from workspace.chat.models import Conversation, ConversationMember
from workspace.core.events import emit
from workspace.core.sse_registry import read_user_events
from workspace.users.serializers import UserSummarySerializer

from .agents import call

User = get_user_model()

TOOL_CALL_STARTED = ToolCallStarted.type
TOOL_CALL_FINISHED = ToolCallFinished.type
GENERATION_STARTED = GenerationStarted.type
GENERATION_FINISHED = GenerationFinished.type

CONVERSATION = str(uuid.uuid4())


def make_tool_call(name="search_web", arguments='{"query": "meteo paris"}'):
    return call(name, arguments, "call_1")


def told(user_id):
    """``(type, data)`` of every event queued for *user_id* on the bot stream."""
    entries, _cursor = read_user_events(STREAM, user_id, 0)
    return [(event["type"], event["data"]) for _seq, event in entries]


def sent(events):
    """``(type, data)`` of each event a provider returned."""
    return [(event["type"], event["data"]) for event, _resume_point in events]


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

    def _html(self, user_id=1):
        ((_type, step),) = told(user_id)
        return step["html"]


class NotifyToolStepTests(StepTestCase):
    def test_tells_each_recipient_and_wakes_their_stream(self):
        with patch("workspace.core.sse_registry.notify_sse") as mock_notify:
            self._started([1, 2])

        for user_id in (1, 2):
            ((event_type, step),) = told(user_id)
            self.assertEqual(event_type, TOOL_CALL_STARTED)
            self.assertEqual(set(step), {"uuid", "conversation", "html"})
            self.assertEqual(step["conversation"], CONVERSATION)
            # Unregistered tool -> default badge, no detail
            self.assertIn("⚡", step["html"])
            self.assertIn("search_web", step["html"])
        self.assertEqual(mock_notify.call_count, 2)
        # Nothing changed in the database: the stream wakes clean.
        mock_notify.assert_any_call(STREAM, 1, dirty=False)
        mock_notify.assert_any_call(STREAM, 2, dirty=False)

    def test_a_conversation_named_by_its_row_key_is_told_as_text(self):
        conversation = uuid.uuid4()

        self._started([1], conversation=conversation)

        ((_type, step),) = told(1)
        self.assertEqual(step["conversation"], str(conversation))

    def test_uses_registry_badge_and_detail(self):
        badge = {
            "icon": "🔍",
            "label": "Web Search",
            "running_label": "Searching the web",
        }
        with (
            patch(
                "workspace.ai.tool_registry.tool_registry.get_badge",
                return_value=badge,
            ),
            patch(
                "workspace.ai.tool_registry.tool_registry.get_detail",
                return_value="meteo paris",
            ),
        ):
            self._started([1])
        html = self._html()
        self.assertIn("🔍", html)
        self.assertIn("Web Search", html)
        self.assertIn("meteo paris", html)

    def test_step_carries_both_tenses(self):
        # The step is pushed before the tool runs, so the row must read
        # "Looking up profile"; the completion that follows carries no HTML,
        # so the same row has to be able to read "Looked up profile" without
        # being re-rendered. Which one shows is CSS, so both labels ship.
        self._started([1], make_tool_call(name="get_current_user_info", arguments="{}"))

        html = self._html()
        self.assertRegex(
            html,
            r'class="ai-step-label-running shrink-0"\s*>\s*Looking up profile',
        )
        self.assertRegex(
            html, r'class="ai-step-label-done shrink-0"\s*>\s*Looked up profile'
        )

    def test_detail_is_escaped(self):
        # The step HTML is injected client-side via x-html and the detail
        # comes from LLM-generated tool arguments: markup must not survive.
        with patch(
            "workspace.ai.tool_registry.tool_registry.get_detail",
            return_value='<script>alert("x")</script>',
        ):
            self._started([1])
        html = self._html()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_detail_is_truncated(self):
        with patch(
            "workspace.ai.tool_registry.tool_registry.get_detail",
            return_value="x" * 500,
        ):
            self._started([1])
        html = self._html()
        self.assertIn("x" * stream_steps.MAX_DETAIL_LEN, html)
        self.assertNotIn("x" * (stream_steps.MAX_DETAIL_LEN + 1), html)

    def test_invalid_arguments_json_falls_back_to_the_raw_string(self):
        self._started([1], make_tool_call(arguments="not json{"))
        html = self._html()
        self.assertIn("search_web", html)
        self.assertIn("not json{", html)

    def test_row_is_expandable_on_its_arguments_and_has_no_result(self):
        self._started([1], make_tool_call(arguments='{"query": "meteo paris"}'))
        html = self._html()
        self.assertIn("<details", html)
        self.assertIn("query", html)
        self.assertIn("meteo paris", html)
        # The step is pushed before the tool runs, so there is no result block.
        self.assertNotIn("<pre", html)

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
            patch(
                "workspace.core.sse_registry.notify_sse",
                side_effect=RuntimeError("redis down"),
            ),
            # The test runner logs what the database wrapper would.
            self.assertLogs("django.test", level="ERROR"),
        ):
            self._started([1])

    def test_never_raises_on_a_row_that_cannot_be_rendered(self):
        with (
            patch(
                "workspace.ai.tool_registry.tool_registry.get_badge",
                side_effect=RuntimeError("registry broken"),
            ),
            self.assertLogs("workspace.ai.services.stream_steps", level="ERROR"),
        ):
            self._started([1])

        self.assertEqual(told(1), [])


class NotifyToolStepDoneTests(StepTestCase):
    def test_tells_each_recipient_and_wakes_their_stream(self):
        with patch("workspace.core.sse_registry.notify_sse") as mock_notify:
            self._done([1, 2])

        for user_id in (1, 2):
            # The row is already on screen with both tenses in it, so ending
            # it names it - there is nothing to render again.
            self.assertEqual(
                told(user_id),
                [
                    (
                        TOOL_CALL_FINISHED,
                        {"uuid": "call_1", "conversation": CONVERSATION},
                    )
                ],
            )
        self.assertEqual(mock_notify.call_count, 2)
        mock_notify.assert_any_call(STREAM, 1, dirty=False)
        mock_notify.assert_any_call(STREAM, 2, dirty=False)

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
            patch(
                "workspace.core.sse_registry.notify_sse",
                side_effect=RuntimeError("redis down"),
            ),
            self.assertLogs("django.test", level="ERROR"),
        ):
            self._done([1])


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

    def _start_generation(self, conversation):
        """A bot response under way in *conversation*, as the task leaves it."""
        return AITask.objects.create(
            owner=self.bot,
            task_type=AITask.TaskType.CHAT,
            status=AITask.Status.RUNNING,
            input_data={"conversation_id": str(conversation.pk)},
        )

    def _step(self, conversation, html="<b>Web Search</b>", call_id="c1"):
        with self.captureOnCommitCallbacks(execute=True):
            emit(
                ToolCallStarted,
                {"uuid": call_id, "conversation": str(conversation), "html": html},
                to=self.user,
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

        entries, _cursor = read_user_events(STREAM, self.user.pk, 0)
        ((_seq, event),) = entries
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
            self.assertEqual(told(user.pk), [(GENERATION_FINISHED, self.about_it)])

    def test_an_end_is_held_back_while_another_reply_is_under_way(self):
        first = self._start_generation(self.conversation)
        second = self._start_generation(self.conversation)

        with self.captureOnCommitCallbacks(execute=True):
            close_task(first, AITask.Status.COMPLETED)
        self.assertEqual(told(self.user.pk), [])

        with self.captureOnCommitCallbacks(execute=True):
            close_task(second, AITask.Status.FAILED)
        self.assertEqual(told(self.user.pk), [(GENERATION_FINISHED, self.about_it)])

    def test_a_reply_already_closed_tells_no_second_end(self):
        task = self._start_generation(self.conversation)
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.FAILED, error="Cancelled by user")
            self.assertFalse(close_task(task, AITask.Status.COMPLETED))

        self.assertEqual(told(self.user.pk), [(GENERATION_FINISHED, self.about_it)])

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
        provider = AIStreamSSEProvider(self.user, None)
        self.assertEqual(provider.get_initial_events(), [])

    def test_a_fresh_connection_learns_which_conversations_are_generating(self):
        # A reload lands with no state: without this the bubble stays down
        # until the next tool, which is a minute away on an image.
        conversation = self._conversation()
        self._start_generation(conversation)

        events = AIStreamSSEProvider(self.user, None).get_initial_events()

        ((event, resume_point),) = events
        self.assertEqual(event["type"], GENERATION_STARTED)
        self.assertEqual(event["data"], {"conversation": str(conversation.pk)})
        self.assertIsNone(resume_point)

    def test_generations_in_other_peoples_conversations_are_not_announced(self):
        stranger = User.objects.create_user(
            username="mallory", email="m@test.com", password="pw"
        )
        conversation = self._conversation(member=False, creator=stranger)
        self._start_generation(conversation)

        self.assertEqual(AIStreamSSEProvider(self.user, None).get_initial_events(), [])

    def test_a_finished_generation_is_not_announced(self):
        # The response landed while the user was away: the connection they
        # reopen on resume must not raise the indicator again.
        conversation = self._conversation()
        task = self._start_generation(conversation)
        task.status = AITask.Status.COMPLETED
        task.save(update_fields=["status"])

        self.assertEqual(AIStreamSSEProvider(self.user, None).get_initial_events(), [])

    def test_queued_steps_are_replayed_for_a_running_generation(self):
        conversation = self._conversation()
        self._start_generation(conversation)
        self._step(conversation.pk)

        provider = AIStreamSSEProvider(self.user, None)
        events = provider.get_initial_events()

        self.assertEqual(
            [event["type"] for event, _resume_point in events],
            [GENERATION_STARTED, TOOL_CALL_STARTED],
        )
        step, resume_point = events[1]
        self.assertEqual(step["data"]["html"], "<b>Web Search</b>")
        # A replay is no place to resume from: the stream stands at the head.
        self.assertIsNone(resume_point)
        # The first poll does not send them twice.
        self.assertEqual(provider.poll(None), [])

    def test_steps_of_a_finished_generation_are_not_replayed(self):
        # The mailbox outlives a generation by its TTL. Replaying those would
        # resurrect a bubble for work that is already done.
        running = self._conversation()
        done = self._conversation()
        self._start_generation(running)
        self._step(done.pk, html="<b>stale</b>")

        events = AIStreamSSEProvider(self.user, None).get_initial_events()

        self.assertEqual(
            sent(events), [(GENERATION_STARTED, {"conversation": str(running.pk)})]
        )

    def test_steps_older_than_the_replay_window_are_not_replayed(self):
        conversation = self._conversation()
        self._start_generation(conversation)
        long_ago = timezone.now() - timedelta(
            seconds=stream_steps.STEP_REPLAY_SECONDS + 1
        )
        with patch("workspace.core.events.timezone.now", return_value=long_ago):
            self._step(conversation.pk, html="<b>old</b>", call_id="c0")
        self._step(conversation.pk, html="<b>recent</b>", call_id="c1")

        events = AIStreamSSEProvider(self.user, None).get_initial_events()

        self.assertEqual(
            [event["data"].get("html") for event, _resume_point in events],
            [None, "<b>recent</b>"],
        )

    def test_a_resumed_connection_is_handed_only_the_steps_it_missed(self):
        """It says where it stood: what came before is already on its page."""
        conversation = self._conversation()
        self._start_generation(conversation)
        self._step(conversation.pk, html="<b>seen</b>", call_id="c0")
        self._step(conversation.pk, html="<b>missed</b>", call_id="c1")

        events = AIStreamSSEProvider(self.user, "1").get_initial_events()

        self.assertEqual(
            [
                (event["type"], event["data"].get("html"), resume_point)
                for event, resume_point in events
            ],
            [
                (GENERATION_STARTED, None, None),
                (TOOL_CALL_STARTED, "<b>missed</b>", "2"),
            ],
        )

    def test_a_resumed_connection_learns_of_the_end_it_missed(self):
        conversation = self._conversation()
        task = self._start_generation(conversation)
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        events = AIStreamSSEProvider(self.user, "0").get_initial_events()

        self.assertEqual(
            sent(events),
            [(GENERATION_FINISHED, {"conversation": str(conversation.pk)})],
        )

    def test_every_connection_of_a_user_receives_each_step(self):
        """Two tabs open two SSE connections sharing one per-user mailbox.

        A step is a broadcast, not a work item: reading it on one connection
        must not hide it from the others.
        """
        tab_a = AIStreamSSEProvider(self.user, None)
        tab_b = AIStreamSSEProvider(self.user, None)
        self._step(CONVERSATION, html="<b>1</b>")

        events_a = tab_a.poll(None)
        events_b = tab_b.poll(None)

        self.assertEqual([e["data"]["html"] for e, _ in events_a], ["<b>1</b>"])
        self.assertEqual([e["data"]["html"] for e, _ in events_b], ["<b>1</b>"])

    def test_poll_streams_steps_with_the_place_to_resume_from(self):
        provider = AIStreamSSEProvider(self.user, None)
        self._step(CONVERSATION, html="<span>Web Search</span>")

        events = provider.poll(None)

        self.assertEqual(len(events), 1)
        event, resume_point = events[0]
        self.assertEqual(event["type"], TOOL_CALL_STARTED)
        self.assertEqual(event["data"]["html"], "<span>Web Search</span>")
        self.assertEqual(resume_point, "1")
        # Cursor advanced: the same step is not re-sent.
        self.assertEqual(provider.poll(None), [])

    def test_steps_queued_before_the_connection_are_not_replayed(self):
        self._step(CONVERSATION, html="old")

        provider = AIStreamSSEProvider(self.user, None)

        self.assertEqual(provider.get_initial_events(), [])
        self.assertEqual(provider.poll(None), [])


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
            (event["type"], event["data"]["conversation"])
            for event, _resume_point in events
            if event["type"] in (GENERATION_STARTED, GENERATION_FINISHED)
        ]

    def _connect(self):
        provider = AIStreamSSEProvider(self.user, None)
        provider.get_initial_events()
        return provider

    def _started(self):
        return [(GENERATION_STARTED, str(self.conversation.pk))]

    def _finished(self):
        return [(GENERATION_FINISHED, str(self.conversation.pk))]

    def test_a_running_generation_is_announced_again_every_heartbeat(self):
        self._start_generation(self.conversation)
        provider = self._connect()

        for _ in range(5):
            self.clock += GENERATING_HEARTBEAT_SECONDS
            self.assertEqual(self._generations(provider.poll(None)), self._started())

    def test_nothing_is_announced_between_heartbeats(self):
        self._start_generation(self.conversation)
        provider = self._connect()

        self.clock += GENERATING_HEARTBEAT_SECONDS - 1

        self.assertEqual(provider.poll(None), [])

    def test_a_generation_that_ends_silently_is_announced_once_as_over(self):
        # A worker killed at its time limit closes nothing: the stream is
        # what lowers the bubble, and saying so once is enough.
        task = self._start_generation(self.conversation)
        provider = self._connect()
        task.status = AITask.Status.FAILED
        task.save(update_fields=["status"])

        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(self._generations(provider.poll(None)), self._finished())
        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(provider.poll(None), [])

    def test_an_end_told_by_the_service_is_not_told_again(self):
        task = self._start_generation(self.conversation)
        provider = self._connect()
        with self.captureOnCommitCallbacks(execute=True):
            close_task(task, AITask.Status.COMPLETED)

        self.assertEqual(self._generations(provider.poll(None)), self._finished())
        self.clock += GENERATING_HEARTBEAT_SECONDS
        self.assertEqual(provider.poll(None), [])

    def test_a_start_told_by_the_service_is_ended_when_its_worker_dies(self):
        provider = self._connect()
        task = self._start_generation(self.conversation)
        with self.captureOnCommitCallbacks(execute=True):
            announce_started(task)
        self.assertEqual(self._generations(provider.poll(None)), self._started())

        task.status = AITask.Status.FAILED
        task.save(update_fields=["status"])
        self.clock += GENERATING_HEARTBEAT_SECONDS

        self.assertEqual(self._generations(provider.poll(None)), self._finished())

    def test_an_idle_connection_stays_quiet(self):
        provider = self._connect()

        self.clock += GENERATING_HEARTBEAT_SECONDS
        with self.assertNumQueries(1):
            self.assertEqual(provider.poll(None), [])

    def test_a_generation_started_after_the_connection_is_announced(self):
        provider = self._connect()
        self._start_generation(self.conversation)

        self.clock += GENERATING_HEARTBEAT_SECONDS

        self.assertEqual(self._generations(provider.poll(None)), self._started())
