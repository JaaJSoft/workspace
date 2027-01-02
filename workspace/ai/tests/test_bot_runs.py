"""A bot reply on its Pydantic AI agent: when it stops, and what it leaves.

The model is scripted and the tools are a registry of this file's own, so
each test says which replies the model gives and reads what the run made
of them. Handlers run for real, on the thread the run gives them.
"""

import threading
import time
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import (
    BinaryContent,
    ModelRequest,
    ModelResponse,
)

from workspace.ai.models import AITask, BotProfile, UserMemory
from workspace.ai.services.bot_runs import StopReason
from workspace.ai.tasks.chat import generate_chat_response
from workspace.ai.tool_registry import ToolOutcome
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.users.services.settings import set_setting

from .agents import (
    BotRunCase,
    RecordingTools,
    call,
    reply,
    scripted,
    tool_results,
)
from .agents import (
    read_call as _read,
)
from .agents import (
    write_call as _write,
)
from .chat_tasks import queue_chat_task

User = get_user_model()


class AnsweredTests(BotRunCase):
    def test_a_reply_without_tools_ends_the_run_at_once(self):
        run = self.run_bot(reply("hello"))

        self.assertIs(run.stop, StopReason.ANSWERED)
        self.assertEqual(run.output, "hello")
        self.assertIsNone(run.tool_data)
        self.assertEqual(len(self.script.requests), 1)
        self.assertEqual(
            self.script.tools,
            [
                "ask_user",
                "confirm_first",
                "explode",
                "fail",
                "read_webpage",
                "show_image",
                "write_note",
            ],
        )

    def test_the_conversation_carries_each_round(self):
        run = self.run_bot(
            reply("looking", _read("c1"), thinking="hmm"), reply("done", thinking="so")
        )

        self.assertEqual(
            tool_results(self.script.sent), [("c1", "read https://c1.test")]
        )
        self.assertEqual(
            run.tool_data,
            [
                {
                    "assistant_content": "looking",
                    "thinking": "hmm",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "read_webpage",
                                "arguments": '{"url":"https://c1.test"}',
                            },
                        }
                    ],
                    "results": [
                        {"tool_call_id": "c1", "content": "read https://c1.test"}
                    ],
                }
            ],
        )
        # The reasoning of the answer is not a round: it is read off the run.
        self.assertEqual(run.thinking, "so")
        self.assertEqual(run.output, "done")

    def test_the_effort_asked_for_holds_for_every_round(self):
        run = self.run_bot(
            reply("", _read("c1")), reply("done"), reasoning_effort="low"
        )

        self.assertEqual(
            [asked["openai_reasoning_effort"] for asked in self.script.settings],
            ["low", "low"],
        )
        self.assertFalse(run.effort_refused)

    def test_no_effort_is_asked_for_unless_said(self):
        self.run_bot(reply("hello"))

        self.assertNotIn("openai_reasoning_effort", self.script.settings[0])

    def test_new_messages_are_what_the_run_added(self):
        run = self.run_bot(reply("", _read("c1")), reply("done"))

        self.assertEqual(len(run.messages), 4)
        self.assertEqual(len(run.new_messages), 3)
        self.assertIsInstance(run.new_messages[0], ModelResponse)
        self.assertEqual(
            [m["kind"] for m in run.raw_messages["messages"]],
            ["request", "response", "request", "response"],
        )

    def test_usage_sums_every_reply_of_the_run(self):
        run = self.run_bot(
            reply("", _read("c1"), input_tokens=100, output_tokens=10),
            reply("done", input_tokens=200, output_tokens=30),
        )

        self.assertEqual((run.usage.input_tokens, run.usage.output_tokens), (300, 40))
        fields = run.task_fields()
        self.assertEqual(
            (fields["prompt_tokens"], fields["completion_tokens"]), (300, 40)
        )
        self.assertEqual(fields["answer_tokens"], 30)
        self.assertEqual(fields["model_used"], "test-model")
        self.assertGreater(fields["generation_seconds"], fields["answer_seconds"])

    def test_nothing_is_slipped_between_a_header_line_and_its_message(self):
        # Instructions handed to the library land after every system message
        # the conversation opens with: after the line that introduces the
        # first message, and so between that line and the message.
        self.run_bot(reply("hello"))

        (request,) = self.script.sent
        self.assertIsNone(request.instructions)
        self.assertEqual([part.content for part in request.parts], ["be helpful", "go"])

    def test_reasoning_written_between_inline_tags_is_cut_from_the_answer(self):
        run = self.run_bot(reply("<thought>let me see</thought>The answer"))

        self.assertEqual(run.output, "The answer")
        self.assertEqual(run.thinking, "let me see")


class EmptyReplyTests(BotRunCase):
    def test_an_empty_reply_is_sent_back_to_the_model_once(self):
        run = self.run_bot(reply(""), reply("Here I am"))

        self.assertEqual(run.output, "Here I am")
        self.assertEqual(len(self.script.requests), 2)

    def test_a_second_empty_reply_fails_the_run(self):
        with self.assertRaises(UnexpectedModelBehavior):
            self.run_bot(reply(""), repeat=True)

        self.assertEqual(len(self.script.requests), 2)

    def test_a_reply_that_is_media_alone_is_an_answer(self):
        def picture(messages, tools):
            return reply("", call("write_note", {}, "c1"))

        run = self.run_bot(picture, reply(""), context={"images": [{"data": b"x"}]})

        self.assertEqual(run.output, "")
        self.assertIs(run.stop, StopReason.ANSWERED)
        self.assertEqual(len(self.script.requests), 2)

    def test_a_run_nobody_waits_on_may_say_nothing(self):
        run = self.run_bot(reply(""), expects_answer=False)

        self.assertEqual(run.output, "")
        self.assertEqual(len(self.script.requests), 1)


class RepeatedReplyTests(BotRunCase):
    def test_a_repeated_reply_is_sent_back_to_the_model(self):
        run = self.run_bot(
            reply("again"), reply("something new"), is_repeat=lambda t: t == "again"
        )

        self.assertEqual(run.output, "something new")
        self.assertEqual(len(self.script.requests), 2)

    def test_it_is_worded_again_without_tools(self):
        self.run_bot(
            reply("", _write("c1")),
            reply("again"),
            reply("new"),
            is_repeat=lambda text: text == "again",
        )

        self.assertEqual(
            [bool(tools) for _, tools in self.script.requests], [True, True, False]
        )

    def test_the_second_one_is_taken_as_it_is(self):
        run = self.run_bot(reply("again"), repeat=True, is_repeat=lambda _: True)

        self.assertEqual(run.output, "again")
        self.assertEqual(len(self.script.requests), 2)

    def test_a_new_reply_is_asked_for_once(self):
        run = self.run_bot(reply("new"), is_repeat=lambda _: False)

        self.assertEqual(run.output, "new")
        self.assertEqual(len(self.script.requests), 1)


@override_settings(AI_MAX_TOOL_ROUNDS=2, AI_MAX_IDENTICAL_TOOL_CALLS=10)
class RoundCapTests(BotRunCase):
    def test_a_round_past_the_cap_is_refused_and_the_tools_taken_away(self):
        def model(messages, tools):
            return reply("", _write(f"c{len(messages)}")) if tools else reply("done")

        run = self.run_bot(model, repeat=True)

        # Two rounds that run, a third that is refused, then no tool on offer.
        self.assertEqual(
            [bool(tools) for _, tools in self.script.requests], [1, 1, 1, 0]
        )
        self.assertEqual(len(self.tools.executed), 2)
        self.assertIs(run.stop, StopReason.ROUND_CAP)
        self.assertEqual(run.output, "done")
        refused = run.tool_data[2]["results"][0]
        self.assertEqual(refused["outcome"], "failed")
        self.assertIn("Not executed", refused["content"])

    def test_an_answer_before_the_cap_is_not_a_cap(self):
        run = self.run_bot(reply("", _write("c1")), reply("done"))

        self.assertIs(run.stop, StopReason.ANSWERED)

    def test_a_run_that_spends_its_rounds_then_answers_was_not_cut_short(self):
        run = self.run_bot(
            reply("", _write("c1", "a")), reply("", _write("c2", "b")), reply("done")
        )

        self.assertEqual(len(self.tools.executed), 2)
        self.assertIs(run.stop, StopReason.ANSWERED)
        self.assertEqual(
            self.script.tools,
            [
                "ask_user",
                "confirm_first",
                "explode",
                "fail",
                "read_webpage",
                "show_image",
                "write_note",
            ],
        )


@override_settings(AI_MAX_IDENTICAL_TOOL_CALLS=3)
class RepeatedToolCallTests(BotRunCase):
    def test_identical_call_runs_at_most_the_configured_number_of_times(self):
        def model(messages, tools):
            return reply("", _write(f"c{len(messages)}")) if tools else reply("done")

        run = self.run_bot(model, repeat=True)

        self.assertEqual(len(self.tools.executed), 3)
        self.assertIs(run.stop, StopReason.REPEAT_LOOP)
        self.assertEqual(run.output, "done")
        # Three rounds that ran, one that was refused, then no tool on offer.
        self.assertEqual(
            [bool(tools) for _, tools in self.script.requests], [1, 1, 1, 1, 0]
        )

    def test_refused_call_reports_why_to_the_model(self):
        def model(messages, tools):
            return reply("", _write(f"c{len(messages)}")) if tools else reply("done")

        run = self.run_bot(model, repeat=True)

        refused = run.tool_data[3]["results"][0]
        self.assertEqual(refused["outcome"], "failed")
        self.assertIn("Not executed", refused["content"])
        self.assertIn("write_note", refused["content"])
        self.assertEqual(tool_results(self.script.sent)[-1][1], refused["content"])

    def test_arguments_in_another_order_are_the_same_call(self):
        same = [
            call("write_note", '{"url": "https://a.test"}', "c1"),
            call("write_note", '{ "url":"https://a.test" }', "c2"),
        ]

        with override_settings(AI_MAX_IDENTICAL_TOOL_CALLS=1):
            self.run_bot(reply("", *same), reply("done"))

        self.assertEqual(self.tools.executed, ["c1"])

    def test_a_model_stuck_on_a_malformed_call_is_stopped_like_any_repeat(self):
        # The library answers such a call itself: it never reaches a tool.
        def model(messages, tools):
            if not tools:
                return reply("done")
            return reply("", call("read_webpage", {"url": 3}, f"c{len(messages)}"))

        run = self.run_bot(model, repeat=True)

        self.assertIs(run.stop, StopReason.REPEAT_LOOP)
        self.assertEqual(len(self.script.requests), 5)
        self.assertEqual(self.tools.executed, [])

    def test_a_model_stuck_on_a_tool_it_invented_is_stopped_too(self):
        def model(messages, tools):
            if not tools:
                return reply("done")
            return reply("", call("made_up", {"n": 1}, f"c{len(messages)}"))

        run = self.run_bot(model, repeat=True)

        self.assertIs(run.stop, StopReason.REPEAT_LOOP)
        self.assertEqual(len(self.script.requests), 5)

    def test_a_refused_repeat_beside_a_malformed_call_is_not_a_loop(self):
        # The model did ask for something else: the round is not all repeats.
        with override_settings(AI_MAX_IDENTICAL_TOOL_CALLS=1):
            run = self.run_bot(
                reply("", _write("c1")),
                reply("", _write("c2"), call("read_webpage", {"url": 3}, "c3")),
                reply("", _write("c4", "other")),
                reply("done"),
            )

        self.assertIs(run.stop, StopReason.ANSWERED)
        self.assertEqual(self.tools.executed, ["c1", "c4"])
        self.assertTrue(all(tools for _, tools in self.script.requests))

    def test_same_tool_with_different_arguments_is_not_a_repeat(self):
        run = self.run_bot(
            *[reply("", _write(f"c{i}", str(i))) for i in range(4)], reply("done")
        )

        self.assertEqual(len(self.tools.executed), 4)
        self.assertIs(run.stop, StopReason.ANSWERED)

    def test_a_round_mixing_a_repeat_and_new_work_continues(self):
        run = self.run_bot(
            reply("", _write("c1")),
            reply("", _write("c2")),
            reply("", _write("c3")),
            reply("", _write("c4"), _write("c5", "b")),
            reply("done"),
        )

        # The duplicate is refused, its sibling still runs, the loop goes on.
        self.assertEqual(self.tools.executed, ["c1", "c2", "c3", "c5"])
        self.assertIs(run.stop, StopReason.ANSWERED)


class AwaitingUserTests(BotRunCase):
    def test_a_tool_waiting_for_the_user_halts_the_run(self):
        run = self.run_bot(
            reply("One question", call("ask_user", {}, "c1")), repeat=True
        )

        self.assertEqual(len(self.script.requests), 1)
        self.assertIs(run.stop, StopReason.AWAITING_USER)
        self.assertEqual(run.output, "One question")
        self.assertEqual(
            run.tool_data[0]["results"], [{"tool_call_id": "c1", "content": "asked"}]
        )

    def test_a_call_that_only_asked_to_confirm_is_recorded_as_such(self):
        with patch("workspace.ai.services.bot_runs.notify_tool_step_done") as finished:
            run = self.run_bot(
                reply("Sure?", call("confirm_first", {}, "c1")),
                repeat=True,
                conversation_id=uuid4(),
            )

        self.assertEqual(
            run.tool_data[0]["results"],
            [
                {
                    "tool_call_id": "c1",
                    "content": "awaiting confirmation",
                    "outcome": "asked",
                }
            ],
        )
        self.assertIs(finished.call_args.args[-1], ToolOutcome.ASKED)

    def test_the_end_of_a_call_says_whether_it_failed(self):
        for name, outcome in (
            ("write_note", ToolOutcome.DONE),
            ("fail", ToolOutcome.FAILED),
        ):
            with (
                self.subTest(name),
                patch(
                    "workspace.ai.services.bot_runs.notify_tool_step_done"
                ) as finished,
            ):
                self.run_bot(
                    reply("", call(name, {}, "c1")),
                    reply("done"),
                    conversation_id=uuid4(),
                )
                self.assertIs(finished.call_args.args[-1], outcome)

    def test_a_question_without_a_word_is_still_a_reply(self):
        run = self.run_bot(reply("", call("ask_user", {}, "c1")), repeat=True)

        self.assertIs(run.stop, StopReason.AWAITING_USER)
        self.assertEqual(run.output, "")
        self.assertEqual(len(self.script.requests), 1)


class CancellationTests(BotRunCase):
    def test_a_run_cancelled_before_it_starts_asks_the_model_nothing(self):
        run = self.run_bot(reply("hello"), is_cancelled=lambda: True)

        self.assertIs(run.stop, StopReason.CANCELLED)
        self.assertEqual(self.script.requests, [])

    def test_a_cancellation_keeps_the_calls_after_it_from_starting(self):
        cancelled = threading.Event()
        self.tools.gate = lambda call_id: cancelled.set()

        run = self.run_bot(
            reply("", _write("c1", "a"), _write("c2", "b"), _write("c3", "c")),
            repeat=True,
            is_cancelled=cancelled.is_set,
        )

        self.assertIs(run.stop, StopReason.CANCELLED)
        self.assertEqual(self.tools.executed, ["c1"])
        self.assertEqual(len(self.script.requests), 1)

    @override_settings(AI_TOOL_CONCURRENCY=2)
    def test_a_call_waiting_for_a_slot_reads_the_cancellation_before_it_runs(self):
        # Six images asked for, four at a time: cancelling during the first
        # four must not generate, and bill, the last two.
        cancelled = threading.Event()

        def gate(call_id):
            cancelled.set()
            time.sleep(0.2)

        self.tools.gate = gate

        run = self.run_bot(
            reply("", *[_read(f"c{i}", str(i)) for i in range(1, 7)]),
            repeat=True,
            is_cancelled=cancelled.is_set,
        )

        self.assertIs(run.stop, StopReason.CANCELLED)
        self.assertLessEqual(len(self.tools.executed), 2)
        self.assertNotIn("c5", self.tools.executed)
        self.assertNotIn("c6", self.tools.executed)

    def test_a_cancellation_read_after_the_round_buys_no_more_model_call(self):
        seen = []
        self.tools.gate = seen.append

        run = self.run_bot(
            reply("", _write("c1")), repeat=True, is_cancelled=lambda: bool(seen)
        )

        self.assertIs(run.stop, StopReason.CANCELLED)
        self.assertEqual(len(self.script.requests), 1)


class ToolFailureTests(BotRunCase):
    def test_a_failing_tool_is_read_by_the_model_and_marked_on_the_record(self):
        run = self.run_bot(reply("", call("fail", {}, "c1")), reply("sorry"))

        (stored,) = run.tool_data[0]["results"]
        self.assertEqual(stored["outcome"], "failed")
        self.assertTrue(stored["content"].startswith("the service is down"))
        self.assertIn("temporary", stored["content"])
        self.assertEqual(run.output, "sorry")

    def test_a_bug_in_a_tool_fails_the_run(self):
        with self.assertRaisesMessage(RuntimeError, "tool exploded"):
            self.run_bot(reply("", call("explode", {}, "c1")), repeat=True)

    def test_a_tool_that_does_not_exist_costs_a_round_not_the_run(self):
        run = self.run_bot(reply("", call("nope", {}, "c1")), reply("done"))

        (stored,) = run.tool_data[0]["results"]
        self.assertEqual(stored["outcome"], "failed")
        self.assertIn("nope", stored["content"])
        self.assertIs(run.stop, StopReason.ANSWERED)

    def test_arguments_the_schema_refuses_are_told_to_the_model(self):
        run = self.run_bot(
            reply("", call("read_webpage", {"url": 3}, "c1")), reply("done")
        )

        (stored,) = run.tool_data[0]["results"]
        self.assertEqual(stored["outcome"], "failed")
        self.assertIn("url", stored["content"])
        self.assertEqual(self.tools.executed, [])

    @override_settings(AI_MAX_TOOL_ROUNDS=6)
    def test_wrong_calls_are_bounded_by_the_rounds(self):
        def model(messages, tools):
            if not tools:
                return reply("done")
            return reply("", call("nope", {"n": len(messages)}, f"c{len(messages)}"))

        run = self.run_bot(model, repeat=True)

        # Six rounds, a seventh that is refused, and the answer.
        self.assertIs(run.stop, StopReason.ROUND_CAP)
        self.assertEqual(len(self.script.requests), 8)


class RecordTests(BotRunCase):
    @override_settings(AI_TOOL_RESULT_STORE_MAX_CHARS=300)
    def test_a_long_result_is_cut_in_the_middle_and_names_its_call(self):
        self.tools.gate = None
        page = "HEAD" + ("p" * 5000) + "TAIL"
        with patch.object(RecordingTools, "_run", lambda tools, ctx, result="ok": page):
            run = self.run_bot(reply("", _read("c1", "doc")), reply("done"))

        stored = run.tool_data[0]["results"][0]["content"]
        self.assertLessEqual(len(stored), 300)
        self.assertTrue(stored.startswith("HEAD"))
        self.assertTrue(stored.endswith("TAIL"))
        self.assertIn("read_webpage(https://doc.test)", stored)
        # The model itself read the page whole.
        self.assertEqual(tool_results(self.script.sent), [("c1", page)])

    def test_an_image_reaches_the_model_and_its_text_the_record(self):
        run = self.run_bot(reply("", call("show_image", {}, "c1")), reply("done"))

        self.assertEqual(
            run.tool_data[0]["results"], [{"tool_call_id": "c1", "content": "a cat"}]
        )
        shown = [
            item
            for message in self.script.sent
            if isinstance(message, ModelRequest)
            for part in message.parts
            for item in (part.content if isinstance(part.content, list) else [])
            if isinstance(item, BinaryContent)
        ]
        self.assertEqual([image.data for image in shown], [b"\x89PNG"])
        stored = str(run.raw_messages)
        self.assertIn("[stripped]", stored)

    def test_the_record_says_why_the_run_stopped(self):
        answered = self.run_bot(reply("hello"))
        halted = self.run_bot(reply("", call("ask_user", {}, "c1")), repeat=True)

        self.assertEqual(answered.raw_messages["stop"], "answered")
        self.assertEqual(halted.raw_messages["stop"], "awaiting_user")

    @override_settings(AI_TOOL_RESULT_TASK_MAX_CHARS=200)
    def test_the_record_keeps_less_of_a_result_than_the_next_turn_does(self):
        page = "HEAD" + ("p" * 5000) + "TAIL"
        with patch.object(RecordingTools, "_run", lambda tools, ctx, result="ok": page):
            run = self.run_bot(reply("", _read("c1", "doc")), reply("done"))

        recorded = run.raw_messages["messages"][2]["parts"][0]["content"]
        self.assertLessEqual(len(recorded), 200)
        self.assertGreater(len(run.tool_data[0]["results"][0]["content"]), 200)

    def test_the_run_context_reaches_the_tools_and_comes_back(self):
        run = self.run_bot(
            reply("", _write("c1")), reply("done"), context={"agent_checkin": True}
        )

        self.assertEqual(
            run.context, {"agent_checkin": True, "written": ["https://a.test"]}
        )


@override_settings(AI_TOOL_CONCURRENCY=4)
class ThreadTests(BotRunCase):
    """Which thread a tool runs on decides which database connection it gets."""

    def test_a_tool_that_runs_alone_runs_on_the_thread_that_started_the_run(self):
        # Where it finds the task's connection, and in a test the open
        # transaction holding the rows the test created.
        self.run_bot(reply("", _write("w1")), reply("done"))

        self.assertEqual(self.tools.threads, {"w1": threading.get_ident()})

    def test_a_lone_read_stays_on_that_thread_too(self):
        # The commonest round there is: a thread and a connection of its own
        # would buy it nothing.
        with patch("workspace.ai.tool_registry.connections") as connections:
            self.run_bot(reply("", _read("c1")), reply("done"))

        self.assertEqual(self.tools.threads, {"c1": threading.get_ident()})
        connections.close_all.assert_not_called()

    def test_a_read_whose_neighbour_was_refused_stays_on_that_thread(self):
        with override_settings(AI_MAX_IDENTICAL_TOOL_CALLS=1):
            self.run_bot(
                reply("", _read("c1", "a")),
                reply("", _read("c2", "a"), _read("c3", "b")),
                reply("done"),
            )

        self.assertEqual(self.tools.threads["c3"], threading.get_ident())

    def test_reads_of_one_round_run_at_the_same_time_in_pool_threads(self):
        # Both calls must be in flight together for the barrier to release.
        barrier = threading.Barrier(2, timeout=10)
        self.tools.gate = lambda call_id: barrier.wait()

        self.run_bot(reply("", _read("c1"), _read("c2")), reply("done"))

        self.assertEqual(self.tools.peak_in_flight, 2)
        self.assertNotIn(threading.get_ident(), self.tools.threads.values())

    def test_results_follow_call_order_not_completion_order(self):
        def gate(call_id):
            # The first call only returns once the second is over.
            deadline = time.monotonic() + 10
            while call_id == "c1" and ("c2", "end") not in self.tools.spans:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)

        self.tools.gate = gate

        run = self.run_bot(reply("", _read("c1"), _read("c2")), reply("done"))

        self.assertEqual(self.tools.spans[-1], ("c1", "end"))
        self.assertEqual(
            [result["tool_call_id"] for result in run.tool_data[0]["results"]],
            ["c1", "c2"],
        )

    def test_a_write_splits_the_round_and_keeps_its_place(self):
        self.run_bot(reply("", _read("r1"), _write("w1"), _read("r2")), reply("done"))

        self.assertEqual(
            self.tools.spans,
            [
                ("r1", "start"),
                ("r1", "end"),
                ("w1", "start"),
                ("w1", "end"),
                ("r2", "start"),
                ("r2", "end"),
            ],
        )

    @override_settings(AI_TOOL_CONCURRENCY=1)
    def test_a_concurrency_of_one_keeps_every_tool_on_the_task_thread(self):
        self.run_bot(reply("", _read("c1"), _read("c2")), reply("done"))

        self.assertEqual(self.tools.peak_in_flight, 1)
        self.assertEqual(set(self.tools.threads.values()), {threading.get_ident()})

    def test_a_pool_thread_hands_its_database_connections_back(self):
        with patch("workspace.ai.tool_registry.connections") as connections:
            self.run_bot(
                reply("", _read("c1"), _read("c2"), _write("w1")), reply("done")
            )

        self.assertEqual(connections.close_all.call_count, 2)


@override_settings(AI_TOOL_CONCURRENCY=4)
class LanguageTests(BotRunCase):
    def tearDown(self):
        cache.clear()

    def test_a_tool_runs_in_the_users_language_on_either_thread(self):
        user = User.objects.create_user(username="alice", password="pw")
        set_setting(user, "core", "language", "fr")

        self.run_bot(
            reply("", _write("w1"), _read("c1"), _read("c2")), reply("done"), user=user
        )

        self.assertEqual(self.tools.languages, {"w1": "fr", "c1": "fr", "c2": "fr"})


class StepTests(BotRunCase):
    """Each call is shown to the conversation while it runs."""

    def run_watched(self, *replies, **options):
        with (
            patch("workspace.ai.services.bot_runs.step_recipients", return_value=[7]),
            patch("workspace.ai.services.bot_runs.notify_tool_step") as started,
            patch("workspace.ai.services.bot_runs.notify_tool_step_done") as done,
        ):
            self.run_bot(*replies, conversation_id="conv-1", **options)
        return (
            [c.args[2].tool_call_id for c in started.call_args_list],
            [c.args[2].tool_call_id for c in done.call_args_list],
        )

    def test_each_call_is_announced_then_reported_done(self):
        started, done = self.run_watched(
            reply("", _write("w1"), _read("c1")), reply("ok")
        )

        self.assertEqual(started, ["w1", "c1"])
        self.assertEqual(done, ["w1", "c1"])

    def test_a_call_that_fails_is_still_reported_done(self):
        started, done = self.run_watched(reply("", call("fail", {}, "c1")), reply("ok"))

        self.assertEqual((started, done), (["c1"], ["c1"]))

    @override_settings(AI_MAX_IDENTICAL_TOOL_CALLS=1)
    def test_a_refused_repeat_announces_nothing(self):
        started, done = self.run_watched(
            reply("", _write("c1"), _write("c2")), reply("ok")
        )

        self.assertEqual((started, done), (["c1"], ["c1"]))

    def test_a_step_that_cannot_be_shown_never_fails_the_reply(self):
        # The tool has run by then: an email is sent, a task created.
        with patch(
            "workspace.ai.services.bot_runs.step_recipients",
            side_effect=RuntimeError("database is locked"),
        ):
            with self.assertLogs("workspace.ai.services.bot_runs", level="ERROR"):
                run = self.run_bot(
                    reply("", _write("w1")), reply("ok"), conversation_id="conv-1"
                )

        self.assertEqual(run.output, "ok")
        self.assertEqual(run.context["written"], ["https://a.test"])

    def test_a_run_outside_a_conversation_shows_nobody_anything(self):
        with patch("workspace.ai.services.bot_runs.notify_tool_step") as started:
            self.run_bot(reply("", _write("w1")), reply("ok"))

        started.assert_not_called()


class RoundTests(BotRunCase):
    """Each round is shown as it starts: the status line of the reply."""

    def run_watched(self, *replies, **options):
        with (
            patch("workspace.ai.services.bot_runs.step_recipients", return_value=[7]),
            patch("workspace.ai.services.bot_runs.notify_round") as announced,
        ):
            run = self.run_bot(*replies, conversation_id="conv-1", **options)
        return run, announced.call_args_list

    def test_each_round_is_announced_with_its_number_and_what_the_model_said(self):
        run, rounds = self.run_watched(
            reply("Looking it up.", _read("c1"), thinking="Need the page."),
            reply("", _write("w1")),
            reply("done"),
        )

        self.assertEqual(
            [(c.args[2], c.args[4].text, c.args[4].thinking) for c in rounds],
            [(1, "Looking it up.", "Need the page."), (2, None, None)],
        )
        # Every round counts from the start of the reply.
        self.assertEqual({c.args[3] for c in rounds}, {rounds[0].args[3]})
        self.assertEqual(run.output, "done")

    def test_an_answer_with_no_tools_announces_no_round(self):
        _run, rounds = self.run_watched(reply("hello"))

        self.assertEqual(rounds, [])

    @override_settings(AI_MAX_TOOL_ROUNDS=1, AI_MAX_IDENTICAL_TOOL_CALLS=10)
    def test_a_round_past_the_cap_is_not_announced(self):
        # Its calls are refused and the model told to answer: no round runs.
        _run, rounds = self.run_watched(
            reply("", _write("c1")), reply("", _write("c2")), reply("done")
        )

        self.assertEqual([c.args[2] for c in rounds], [1])

    def test_a_round_that_cannot_be_shown_never_fails_the_reply(self):
        with (
            patch("workspace.ai.services.bot_runs.step_recipients", return_value=[7]),
            patch(
                "workspace.ai.services.bot_runs.notify_round",
                side_effect=RuntimeError("database is locked"),
            ),
            self.assertLogs("workspace.ai.services.bot_runs", level="ERROR"),
        ):
            run = self.run_bot(
                reply("", _write("w1")), reply("ok"), conversation_id="conv-1"
            )

        self.assertEqual(run.output, "ok")


class TimeoutTests(BotRunCase):
    """Past ``AI_RUN_TIMEOUT`` the reply ends on the rounds it had finished."""

    @override_settings(AI_RUN_TIMEOUT=0.5)
    def test_a_round_still_running_at_the_deadline_is_dropped(self):
        self.tools.gate = lambda call_id: call_id == "w2" and time.sleep(1.5)

        run = self.run_bot(
            reply("", _write("w1", "a")),
            reply("Next page.", _write("w2", "b")),
            reply("done"),
        )

        self.assertIs(run.stop, StopReason.TIMED_OUT)
        self.assertEqual(run.output, "")
        # The model was not asked again once the time was up.
        self.assertEqual(len(self.script.requests), 2)
        (round_,) = run.tool_data
        self.assertEqual(round_["tool_calls"][0]["id"], "w1")
        self.assertEqual([r["tool_call_id"] for r in round_["results"]], ["w1"])

    @override_settings(AI_RUN_TIMEOUT=0.5)
    def test_a_first_round_still_running_at_the_deadline_leaves_no_call(self):
        # The history the library hands out is the one it keeps appending
        # to: the calls of the round under way must not land in it.
        self.tools.gate = lambda call_id: time.sleep(1.5)

        run = self.run_bot(reply("", _write("w1")), reply("done"))

        self.assertIs(run.stop, StopReason.TIMED_OUT)
        self.assertEqual(run.new_messages, [])
        self.assertIsNone(run.tool_data)

    @override_settings(AI_RUN_TIMEOUT=0.5)
    def test_a_model_still_answering_at_the_deadline_keeps_the_rounds_before(self):
        def slow(messages, tools):
            time.sleep(1.5)
            return reply("too late")

        run = self.run_bot(reply("", _read("c1")), slow)

        self.assertIs(run.stop, StopReason.TIMED_OUT)
        self.assertEqual(run.output, "")
        (round_,) = run.tool_data
        self.assertEqual([r["tool_call_id"] for r in round_["results"]], ["c1"])
        self.assertEqual(run.raw_messages["stop"], "timed_out")

    @override_settings(AI_RUN_TIMEOUT=0.5)
    def test_a_timeout_raised_inside_the_run_is_no_deadline(self):
        def model(messages, tools):
            raise TimeoutError("the backend timed out")

        with self.assertRaises(TimeoutError):
            self.run_bot(model)

    def test_a_reply_within_the_deadline_is_not_cut_short(self):
        run = self.run_bot(reply("", _write("w1")), reply("done"))

        self.assertIs(run.stop, StopReason.ANSWERED)
        self.assertEqual(run.output, "done")


@override_settings(AI_API_KEY="test-key", CELERY_TASK_ALWAYS_EAGER=True)
class ChatReplyTests(TestCase):
    """The chat task end to end, with the registered tools."""

    def setUp(self):
        self.user = User.objects.create_user(username="user", password="pass123")
        self.bot_user = User.objects.create_user(username="bot", password="pass123")
        self.bot_profile = BotProfile.objects.create(
            user=self.bot_user, system_prompt="You are a test bot.", is_public=True
        )
        # Titled, so that a reply does not go on to ask a model for a title.
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user, title="Test"
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.bot_user
        )
        self.message = Message.objects.create(
            conversation=self.conversation, author=self.user, body="My name is Pierre"
        )

    def tearDown(self):
        cache.clear()

    def test_a_tool_writes_through_the_tasks_own_connection_then_the_bot_answers(self):
        with scripted(
            reply(
                "",
                call("save_memory", {"key": "name", "content": "Pierre"}, "call_abc"),
                input_tokens=20,
                output_tokens=10,
            ),
            reply("Got it, Pierre!", input_tokens=30, output_tokens=8),
        ) as script:
            result = generate_chat_response(
                queue_chat_task(self.conversation, self.message, self.bot_user)
            )

        self.assertEqual(result["status"], "ok", result)
        # Written inside this test's transaction: the tool ran on the thread
        # that started the run, not on one with a connection of its own.
        memory = UserMemory.objects.get(user=self.user, bot=self.bot_user, key="name")
        self.assertEqual(memory.content, "Pierre")
        bot_message = Message.objects.get(author=self.bot_user)
        self.assertEqual(bot_message.body, "Got it, Pierre!")
        (round_,) = bot_message.tool_data
        self.assertEqual(round_["tool_calls"][0]["function"]["name"], "save_memory")
        self.assertEqual(round_["results"][0]["tool_call_id"], "call_abc")
        task = AITask.objects.get(chat_message=bot_message)
        self.assertEqual(task.status, AITask.Status.COMPLETED)
        self.assertEqual((task.prompt_tokens, task.completion_tokens), (50, 18))
        self.assertEqual(task.model_used, "test-model")
        self.assertEqual(len(task.raw_messages["messages"]), 4)
        self.assertIn("save_memory", script.tools)

    def test_the_model_is_sent_the_chat_prompt_and_the_users_message(self):
        with scripted(reply("Hello")) as script:
            generate_chat_response(
                queue_chat_task(self.conversation, self.message, self.bot_user)
            )

        (request,) = script.sent
        self.assertIn("You are a test bot.", request.parts[0].content)
        self.assertIn("My name is Pierre", [part.content for part in request.parts])

    @override_settings(AI_RUN_TIMEOUT=0.5)
    def test_a_reply_past_its_deadline_posts_the_steps_it_finished(self):
        set_setting(self.user, "core", "language", "fr")

        def slow(messages, tools):
            time.sleep(1.5)
            return reply("too late")

        with scripted(
            reply(
                "",
                call("save_memory", {"key": "name", "content": "Pierre"}, "call_abc"),
            ),
            slow,
        ):
            result = generate_chat_response(
                queue_chat_task(self.conversation, self.message, self.bot_user)
            )

        self.assertEqual(result["status"], "ok", result)
        bot_message = Message.objects.get(author=self.bot_user)
        self.assertTrue(bot_message.body.startswith("⏱️ J’ai dû m’arrêter"))
        self.assertNotIn("too late", bot_message.body)
        (round_,) = bot_message.tool_data
        self.assertEqual(round_["results"][0]["tool_call_id"], "call_abc")
        task = AITask.objects.get(chat_message=bot_message)
        self.assertEqual(task.raw_messages["stop"], "timed_out")
        # The notice is no answer: a message it had read keeps its own reply.
        self.assertEqual(task.input_data["answers"], [])
