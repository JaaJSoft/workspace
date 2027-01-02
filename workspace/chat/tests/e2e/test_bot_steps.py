"""E2E: a progress row ends when its own call ends, not when the next starts.

A round dispatches independent tool calls together, so their rows arrive
together and finish in any order. Which one still reads as running cannot be
deduced from their order any more - the browser is told per call.

Drives the events the step services really emit through the same window
event the SSE client dispatches, so everything from the Alpine binding down
is the production path.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import os
import re

from playwright.sync_api import expect

from workspace.ai.events import STREAM
from workspace.ai.models import BotProfile
from workspace.ai.services.stream_steps import (
    notify_tool_step,
    notify_tool_step_done,
)
from workspace.ai.tests.agents import call
from workspace.ai.tool_registry import ToolOutcome
from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core.sse_registry import read_user_events

SHOTS = os.environ.get("SHOTS")


def _tool_call(call_id, name, arguments="{}"):
    return call(name, arguments, call_id)


class _BotStepCase(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="step-watcher", password="pass12345")
        self.peer = self.create_user(username="step-peer")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, self.peer):
            ConversationMember.objects.create(
                conversation=self.conversation, user=member
            )
        self._cursor = 0

        self.profile_call = _tool_call("call_profile", "get_current_user_info")
        self.weather_call = _tool_call(
            "call_weather", "get_weather", '{"location": "Lyon"}'
        )

    def _deliver(self):
        """Hand the browser what the mailbox holds, as the SSE client does."""
        entries, self._cursor = read_user_events(STREAM, self.user.id, self._cursor)
        for _seq, event in entries:
            self.page.evaluate(
                "([type, data]) => window.dispatchEvent("
                "new CustomEvent('sse:' + type, { detail: data }))",
                [event["type"], event["data"]],
            )

    def _open_conversation(self):
        """Land straight in the conversation - the sidebar it would be
        picked from is collapsed at a mobile viewport."""
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")
        expect(self.page.locator("#messages-container")).to_be_attached()

    def _shoot(self, name):
        """Capture the pane when SHOTS names a directory (PR screenshots)."""
        if SHOTS:
            self.page.screenshot(path=f"{SHOTS}/{name}.png", full_page=False)


class BotStepRowTests(_BotStepCase):
    def test_a_row_ends_when_its_own_call_ends(self):
        self._open_conversation()

        notify_tool_step([self.user.id], self.conversation.pk, self.profile_call)
        notify_tool_step([self.user.id], self.conversation.pk, self.weather_call)
        self._deliver()

        # Both calls were dispatched together, so both rows read as running.
        expect(self.page.get_by_text("Looking up profile")).to_be_visible()
        expect(self.page.get_by_text("Checking the weather")).to_be_visible()
        expect(self.page.get_by_text("Looked up profile")).to_be_hidden()
        self._shoot("steps-both-running")

        notify_tool_step_done([self.user.id], self.conversation.pk, self.profile_call)
        self._deliver()

        # The first call ended; the second, still in flight, is the one shown
        # last and would have been the only running row under the old rule.
        expect(self.page.get_by_text("Looked up profile")).to_be_visible()
        expect(self.page.get_by_text("Looking up profile")).to_be_hidden()
        expect(self.page.get_by_text("Checking the weather")).to_be_visible()
        self._shoot("steps-one-done")

        notify_tool_step_done([self.user.id], self.conversation.pk, self.weather_call)
        self._deliver()

        expect(self.page.get_by_text("Checked the weather")).to_be_visible()
        expect(self.page.get_by_text("Checking the weather")).to_be_hidden()
        # Every tool has reported back and the reply is still being written:
        # the dots are what says the bot has not gone quiet.
        expect(self.page.locator(".ai-thinking-dots")).to_be_visible()
        self._shoot("steps-all-done")

    def test_a_row_names_its_call_and_opens_on_what_it_was_called_with(self):
        self._open_conversation()

        notify_tool_step([self.user.id], self.conversation.pk, self.weather_call)
        self._deliver()

        # The event named the tool and its arguments; the row is drawn here.
        row = self.page.locator("ai-tool-call")
        expect(row).to_contain_text("Checking the weather")
        expect(row.get_by_text("Lyon", exact=True)).to_be_visible()
        expect(row.get_by_text("location")).to_be_hidden()

        row.locator("summary").click()
        expect(row.get_by_text("location")).to_be_visible()

        # Ending the call redraws the row in place: the reader keeps it open.
        notify_tool_step_done([self.user.id], self.conversation.pk, self.weather_call)
        self._deliver()
        expect(row).to_contain_text("Checked the weather")
        expect(row.get_by_text("location")).to_be_visible()

    def test_a_row_says_when_its_call_did_nothing(self):
        asked = _tool_call("call_asked", "send_email", '{"subject": "Q3 figures"}')
        failed = _tool_call("call_failed", "draft_email", '{"subject": "Lunch"}')
        self._open_conversation()

        for tool_call, outcome in (
            (asked, ToolOutcome.ASKED),
            (failed, ToolOutcome.FAILED),
        ):
            notify_tool_step([self.user.id], self.conversation.pk, tool_call)
            notify_tool_step_done(
                [self.user.id], self.conversation.pk, tool_call, outcome
            )
        self._deliver()

        expect(self.page.get_by_text("Asked to send an email")).to_be_visible()
        expect(self.page.get_by_text("Sent an email")).to_have_count(0)
        row = self.page.locator("ai-tool-call[error]")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Drafted an email")
        self._shoot("steps-did-nothing")

    def test_rows_survive_a_narrow_pane(self):
        # The detail truncates at this width; the label and its marker are
        # what the row is for and must stay readable.
        self.page.set_viewport_size({"width": 390, "height": 844})
        self._open_conversation()

        notify_tool_step([self.user.id], self.conversation.pk, self.profile_call)
        notify_tool_step([self.user.id], self.conversation.pk, self.weather_call)
        notify_tool_step_done([self.user.id], self.conversation.pk, self.profile_call)
        self._deliver()

        expect(self.page.get_by_text("Looked up profile")).to_be_visible()
        expect(self.page.get_by_text("Checking the weather")).to_be_visible()
        self._shoot("steps-mobile")

    def test_rows_keep_their_call_order_when_the_second_ends_first(self):
        self._open_conversation()

        notify_tool_step([self.user.id], self.conversation.pk, self.profile_call)
        notify_tool_step([self.user.id], self.conversation.pk, self.weather_call)
        notify_tool_step_done([self.user.id], self.conversation.pk, self.weather_call)
        self._deliver()

        # Exactly one row reads as finished: the second, whose call ended.
        expect(self.page.locator("ai-tool-call:not([running])")).to_have_count(1)
        expect(self.page.get_by_text("Checked the weather")).to_be_visible()
        expect(self.page.get_by_text("Looking up profile")).to_be_visible()


class BotStepScrollTests(_BotStepCase):
    """The rows stack at the end of the conversation, under its last message."""

    # Past the window in which opening the conversation keeps its end in view
    # (FOLLOW_SETTLE_MS in messages.js): a tool rarely starts sooner.
    SETTLED_MS = 3500

    def setUp(self):
        super().setUp()
        for index in range(40):
            Message.objects.create(
                conversation=self.conversation,
                author=self.peer,
                body=f"Message {index}",
                body_html=f"<p>Message {index}</p>",
            )

    def _distance_from_end(self):
        return self.page.evaluate(
            "() => { const c = document.querySelector('[x-ref=messagesContainer]');"
            " return c.scrollHeight - c.scrollTop - c.clientHeight; }"
        )

    def _run_tools(self):
        for index in range(4):
            tool_call = _tool_call(
                f"call_{index}", "get_weather", f'{{"location": "City {index}"}}'
            )
            notify_tool_step([self.user.id], self.conversation.pk, tool_call)
            self._deliver()
            self.page.wait_for_timeout(100)

    def _last_message(self):
        # The sidebar row previews it too, once the list has loaded.
        messages = self.page.locator("#messages-container")
        return messages.get_by_text("Message 39", exact=True)

    def test_a_reader_at_the_end_follows_the_tools_as_they_run(self):
        self._open_conversation()
        expect(self._last_message()).to_be_in_viewport()
        self.page.wait_for_timeout(self.SETTLED_MS)

        self._run_tools()

        rows = self.page.locator("ai-tool-call")
        expect(rows).to_have_count(4)
        self._shoot("steps-follow-end")
        expect(rows.last).to_be_in_viewport()
        self.assertLess(self._distance_from_end(), 8)

    def test_opening_a_row_right_after_a_tool_starts_does_not_scroll(self):
        # Following the bubble is about what the reply adds, not about a row
        # the reader unfolds to read what a tool was called with.
        self._open_conversation()
        expect(self._last_message()).to_be_in_viewport()
        self.page.wait_for_timeout(self.SETTLED_MS)
        self._run_tools()
        container = self.page.locator("[x-ref=messagesContainer]")
        top = container.evaluate("c => c.scrollTop")

        self.page.locator("ai-tool-call").last.locator("summary").click()
        expect(self.page.get_by_text("location").last).to_be_visible()
        self.page.wait_for_timeout(300)

        self.assertEqual(container.evaluate("c => c.scrollTop"), top)

    def test_a_reader_further_up_is_left_where_they_are(self):
        self._open_conversation()
        expect(self._last_message()).to_be_in_viewport()
        self.page.locator("[x-ref=messagesContainer]").evaluate(
            "c => { c.scrollTop = 0; }"
        )
        self.page.wait_for_timeout(self.SETTLED_MS)

        self._run_tools()

        rows = self.page.locator("ai-tool-call")
        expect(rows).to_have_count(4)
        expect(rows.last).not_to_be_in_viewport()
        self.assertEqual(
            self.page.locator("[x-ref=messagesContainer]").evaluate("c => c.scrollTop"),
            0,
        )


class ToolTimelineTests(PlaywrightTestCase):
    """The tools of a finished reply are the same rows, with what each one
    answered."""

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="reader", password="pass12345")
        self.bot = self.create_user(username="helper-bot")
        BotProfile.objects.create(user=self.bot)
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        for member in (self.user, self.bot):
            ConversationMember.objects.create(
                conversation=self.conversation, user=member
            )

    def _reply(self, *calls):
        """A reply of the bot that ran *calls*: ``(name, arguments, result,
        failed)`` each."""
        Message.objects.create(
            conversation=self.conversation,
            author=self.bot,
            body="Here you go.",
            body_html="<p>Here you go.</p>",
            tool_data=[
                {
                    "assistant_content": "",
                    "tool_calls": [
                        {
                            "id": f"call_{index}",
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                        for index, (name, arguments, _result, _failed) in enumerate(
                            calls
                        )
                    ],
                    "results": [
                        {
                            "tool_call_id": f"call_{index}",
                            "content": result,
                            **({"outcome": "failed"} if failed else {}),
                        }
                        for index, (_name, _arguments, result, failed) in enumerate(
                            calls
                        )
                    ],
                }
            ],
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")
        messages = self.page.locator("#messages-container")
        expect(messages.get_by_text("Here you go.")).to_be_visible()

    def test_a_finished_call_shows_its_label_and_opens_on_its_result(self):
        self._reply(("get_weather", '{"location": "Lyon", "days": 2}', "12 C", False))

        row = self.page.locator("ai-tool-call")
        expect(row).to_contain_text("Checked the weather")
        expect(row.get_by_text("Lyon", exact=True)).to_be_visible()
        expect(row.get_by_text("12 C")).to_be_hidden()

        row.locator("summary").click()
        expect(row.get_by_text("12 C")).to_be_visible()
        # A value that is not text shows as the JSON it was written in.
        expect(row.get_by_text("days")).to_be_visible()
        expect(row).to_contain_text(": 2")
        if SHOTS:
            self.page.screenshot(path=f"{SHOTS}/timeline-open.png", full_page=False)

    def test_a_failed_call_reads_as_one(self):
        self._reply(("get_weather", '{"location": "Lyon"}', "no such place", True))

        row = self.page.locator("ai-tool-call")
        expect(row.locator("summary")).to_have_class(re.compile(r"text-error"))

    def test_arguments_that_are_no_object_show_as_they_stand(self):
        self._reply(("get_weather", "{not json", "", False))

        row = self.page.locator("ai-tool-call")
        row.locator("summary").click()
        expect(row.get_by_text("{not json")).to_be_visible()

    def test_a_tool_no_longer_registered_shows_under_its_name(self):
        self._reply(("retired_tool", "{}", "", False))

        expect(self.page.locator("ai-tool-call")).to_contain_text("retired_tool")

    def test_a_connecting_row_draws_only_its_own_icon(self):
        self._reply(("get_weather", '{"location": "Lyon"}', "12 C", False))
        result = self.page.evaluate(
            """() => {
              const bystander = document.querySelector('svg[data-lucide]');
              const row = document.createElement('ai-tool-call');
              row.setAttribute('label', 'Checked the weather');
              document.querySelector('ai-tool-call').after(row);
              return {
                drawn: Array.from(row.querySelectorAll('svg[data-lucide]'), (svg) => svg.getAttribute('data-lucide')),
                placeholders: row.querySelectorAll('i[data-lucide]').length,
                bystanderKept: document.contains(bystander),
              };
            }"""
        )
        self.assertEqual(
            result,
            {"drawn": ["chevron-down"], "placeholders": 0, "bystanderKept": True},
        )
