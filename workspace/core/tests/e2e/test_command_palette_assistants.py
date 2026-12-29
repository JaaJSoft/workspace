"""Asking an assistant from the command palette.

What is typed becomes the first message of a temporary conversation, and the
answer shows in the palette, in place of the search.
"""

from unittest.mock import patch

from django.test import override_settings
from playwright.sync_api import expect

from workspace.ai.models import AITask, BotProfile
from workspace.chat.models import Conversation, Message
from workspace.chat.services.posting import post_message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase

PALETTE = ".navbar [x-data*='commandPaletteDropdown']"


@override_settings(AI_API_KEY="test")
class CommandPaletteAssistantTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        for name in ("ada", "bob"):
            bot = self.create_user(username=name)
            BotProfile.objects.create(user=bot, is_public=True)
        # No worker runs here: a reply asked for stays queued.
        queue = patch("workspace.ai.tasks.chat.generate_chat_response.delay")
        queue.start()
        self.addCleanup(queue.stop)
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/users/settings")
        # .first: the navbar carries the palette twice, desktop then mobile.
        self.palette = self.page.locator(PALETTE).first
        self.input = self.palette.locator("input[type=text]")
        self.turns = self.palette.locator("[data-palette-turn]")
        self.input.click()

    def _assistants(self):
        return self.palette.locator("[data-palette-item]").locator("visible=true")

    def _expect_asked(self, assistant, question):
        expect(self.turns).to_have_count(1)
        expect(self.turns).to_contain_text(question)
        expect(self.turns).to_contain_text("Working on it...")
        self.assertNotIn("/chat/", self.page.url)
        message = Message.objects.get()
        self.assertEqual(message.body, question)
        self.assertEqual(message.author, self.user)
        self.assertTrue(
            message.conversation.members.filter(user__username=assistant).exists()
        )
        self.assertEqual(
            AITask.objects.get().input_data["message_id"], str(message.uuid)
        )

    def test_a_search_is_handed_to_the_assistant_with_ctrl_enter(self):
        self.page.keyboard.type("zebra crossing")
        expect(self._assistants()).to_have_count(1)
        expect(self._assistants()).to_contain_text("zebra crossing")

        self.page.keyboard.press("Control+Enter")

        self._expect_asked("ada", "zebra crossing")

    def test_the_arrows_reach_the_assistant_under_the_results(self):
        # Matches the action that opens the notes, and nothing else.
        self.page.keyboard.type("new note")
        expect(self.palette.locator("a[href='/notes?action=new']")).to_be_visible()
        expect(self._assistants()).to_have_count(1)

        # Up from no selection is the last row.
        self.page.keyboard.press("ArrowUp")
        self.page.keyboard.press("Enter")

        self._expect_asked("ada", "new note")

    def test_the_question_mark_offers_every_assistant(self):
        self.page.keyboard.type("? what is due")
        expect(self._assistants()).to_have_count(2)

        self.page.keyboard.press("ArrowDown")
        self.page.keyboard.press("ArrowDown")
        self.page.keyboard.press("Enter")

        self._expect_asked("bob", "what is due")

    def _answer(self, body):
        """The reply no worker wrote, then what the stream says of it."""
        conversation = Conversation.objects.get()
        bot = conversation.members.exclude(user=self.user).get().user
        post_message(conversation, bot, body, body_html=render_message_body(body))
        self.page.evaluate(
            """detail => window.dispatchEvent(
                new CustomEvent('sse:ai.generation.finished', { detail }))""",
            {"conversation": str(conversation.pk)},
        )
        return conversation

    def test_the_answer_shows_in_the_palette_and_is_followed_up_there(self):
        self.page.keyboard.type("? what is due")
        expect(self._assistants()).to_have_count(2)
        self.page.keyboard.press("Enter")
        self._expect_asked("ada", "what is due")

        with self.page.expect_request("**/read"):
            conversation = self._answer("**Two** things")
        expect(self.turns.locator("strong")).to_have_text("Two")
        expect(self.input).to_be_focused()

        self.page.keyboard.type("and tomorrow?")
        self.page.keyboard.press("Enter")
        expect(self.turns).to_have_count(2)
        expect(self.turns.last).to_contain_text("and tomorrow?")
        self.assertEqual(conversation.messages.count(), 3)

    def test_an_answer_left_is_one_click_away_until_the_next_question(self):
        self.page.keyboard.type("? what is due")
        expect(self._assistants()).to_have_count(2)
        self.page.keyboard.press("Enter")
        expect(self.turns).to_have_count(1)
        self._answer("Two things")
        expect(self.turns).to_contain_text("Two things")

        self.palette.get_by_role("button", name="Back to the search").click()
        expect(self.turns).to_have_count(0)
        self.palette.get_by_title("Back to the answer").click()
        expect(self.turns).to_contain_text("Two things")

    def test_opening_it_in_chat_keeps_the_conversation(self):
        self.page.keyboard.type("? what is due")
        expect(self._assistants()).to_have_count(2)
        self.page.keyboard.press("Enter")
        expect(self.turns).to_have_count(1)
        conversation = self._answer("Two things")
        self.assertTrue(conversation.is_temporary)

        with self.page.expect_response(
            lambda r: r.request.method == "PATCH" and str(conversation.pk) in r.url
        ):
            self.palette.get_by_role("link", name="Open in Chat").click()

        expect(self.page.locator("#message-list-items")).to_contain_text("Two things")
        conversation.refresh_from_db()
        self.assertFalse(conversation.is_temporary)
        self.page.reload()
        expect(
            self.page.locator(f"[data-conversation-row='{conversation.pk}']")
        ).to_have_count(1)

    def test_a_refused_question_stays_in_the_palette_with_the_reason(self):
        self.page.route(
            "**/messages",
            lambda route: route.fulfill(
                status=400, json={"body": ["This message is too long."]}
            ),
        )
        self.page.keyboard.type("? what is due")
        expect(self._assistants()).to_have_count(2)
        self.page.keyboard.press("Enter")

        expect(self.palette.locator("inline-alert")).to_contain_text(
            "This message is too long."
        )
        expect(self.input).to_have_value("? what is due")

    def test_a_question_refused_once_the_mobile_search_is_closed_opens_it_again(self):
        self.page.set_viewport_size({"width": 412, "height": 915})
        self.page.reload()
        pending = []
        self.page.route("**/messages", pending.append)
        self.page.locator("[x-data*='mobileSearchOpen'] > button").click()
        palette = self.page.locator(PALETTE).nth(1)
        question = palette.locator("input[type=text]")
        expect(question).to_be_focused()
        self.page.keyboard.type("? what is due")
        expect(palette.locator("[data-palette-item]")).to_have_count(2)
        with self.page.expect_request("**/messages"):
            self.page.keyboard.press("Enter")
        palette.get_by_label("Close search", exact=True).click()
        expect(question).to_be_hidden()

        pending[0].fulfill(status=400, json={"body": ["This message is too long."]})

        expect(palette.locator("inline-alert")).to_contain_text(
            "This message is too long."
        )
        expect(palette.locator("inline-alert")).to_be_visible()
        expect(question).to_have_value("? what is due")


@override_settings(AI_API_KEY="")
class CommandPaletteWithoutAITests(PlaywrightTestCase):
    def test_a_server_without_ai_offers_no_assistant(self):
        self.login_as(self.create_user(username="alice"))
        self.page.goto(f"{self.live_server_url}/users/settings")
        self.page.locator(f"{PALETTE} input[type=text]").first.click()
        with self.page.expect_request(lambda r: "/api/v1/search" in r.url):
            self.page.keyboard.type("?zebra")
        palette = self.page.locator(PALETTE).first
        expect(palette.get_by_role("button", name="> actions")).to_be_visible()
        expect(self.page.locator("[data-palette-item]")).to_have_count(0)
