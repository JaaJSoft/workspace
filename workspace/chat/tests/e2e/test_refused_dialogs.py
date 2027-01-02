"""E2E: the dialogs that start a conversation say why it was refused.

Both are modal: a message has to be inside them to be seen, and the browser
tells a dialog closed some time after it did, when it may be open again.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.core.cache import cache
from django.test import override_settings
from playwright.sync_api import expect

from workspace.ai.models import AgentGoal, BotProfile
from workspace.chat.models import Conversation
from workspace.common.tests.e2e.base import PlaywrightTestCase

OBJECTIVE = "Follow the apartment listings"


@override_settings(AI_API_KEY="e2e-dummy")
class RefusedDialogsTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="writer")
        self.bot = self.create_user(username="helper")
        BotProfile.objects.create(user=self.bot, is_public=True)
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat")
        # The debug toolbar overlays the page and swallows pointer events.
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self.picker = self.page.locator("dialog").filter(
            has=self.page.get_by_role("heading", name="Start AI Chat")
        )
        self.objective = self.picker.locator("textarea")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open_picker(self):
        self.page.locator('[title="New AI Chat"]:visible').first.click()
        expect(self.picker).to_be_visible()

    def _draft_goal(self):
        self._open_picker()
        self.picker.get_by_role("button", name="Agent mode").click()
        self.objective.fill(OBJECTIVE)

    def _pick_bot(self):
        self.picker.get_by_role("button", name="helper").click()

    def test_a_goal_lost_at_once_comes_back_in_the_picker_and_can_be_retried(self):
        self._draft_goal()
        self.page.route("**/goals", lambda route: route.abort())
        self._pick_bot()

        expect(self.picker.get_by_text("Could not create the goal.")).to_be_visible()
        expect(self.page.locator("#messages-container")).to_be_attached()
        expect(self.objective).to_have_value(OBJECTIVE)

        self.page.unroute("**/goals")
        with self.page.expect_response("**/goals") as response:
            self._pick_bot()
        self.assertEqual(response.value.status, 201)
        expect(self.picker).to_be_hidden()
        self.assertEqual(AgentGoal.objects.get().goal, OBJECTIVE)
        self.assertEqual(Conversation.objects.count(), 1)

    def test_a_conversation_lost_at_once_keeps_the_draft(self):
        self._draft_goal()
        # Failed in the page itself, ahead of the dialog's own close event.
        self.page.evaluate(
            "() => { window.fetch = async () => { throw new TypeError(); }; }"
        )
        self._pick_bot()

        expect(
            self.picker.get_by_text("Could not start the conversation.")
        ).to_be_visible()
        # The close event comes with a frame: two of them leave it behind.
        self.page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        expect(self.picker).to_be_visible()
        expect(self.objective).to_have_value(OBJECTIVE)

    def test_every_way_out_of_the_picker_drops_the_draft(self):
        ways_out = {
            "header": lambda: self.picker.locator(".modal-box button").first.click(),
            "cancel": lambda: self.picker.get_by_role("button", name="Cancel").click(),
            "escape": lambda: self.page.keyboard.press("Escape"),
            "backdrop": lambda: self.page.mouse.click(5, 5),
        }
        for name, leave in ways_out.items():
            with self.subTest(way_out=name):
                self._draft_goal()
                leave()
                expect(self.picker).to_be_hidden()
                self._open_picker()
                expect(self.objective).to_be_hidden()
                expect(self.objective).to_have_value("")
                self.picker.get_by_role("button", name="Cancel").click()
                expect(self.picker).to_be_hidden()

    def test_a_refused_new_conversation_says_why_in_its_dialog(self):
        for name in ("alice", "bob"):
            self.create_user(username=name)
        self.page.locator('[title^="New conversation"]:visible').first.click()
        dialog = self.page.locator("dialog[open]").filter(
            has=self.page.get_by_role("heading", name="New conversation")
        )
        for name in ("alice", "bob"):
            dialog.get_by_placeholder("Search users...").fill(name)
            dialog.locator(".menu button").filter(has_text=name).click()
        dialog.get_by_placeholder("e.g. Project Team").fill("x" * 256)
        dialog.get_by_role("button", name="Start chat").click()

        expect(dialog.locator("inline-alert")).to_contain_text("255")
        expect(dialog.get_by_role("button", name="Start chat")).to_be_enabled()
        self.assertEqual(Conversation.objects.count(), 0)
