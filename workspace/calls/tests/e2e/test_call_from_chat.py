"""E2E: a conversation opens its call in a tab of its own, and follows it."""

from playwright.sync_api import expect

from workspace.calls.models import Participant

from .base import CallBrowserTestCase


class CallFromChatTests(CallBrowserTestCase):
    def open_conversation(self, page):
        page.goto(f"{self.live_server_url}/chat/{self.conversation.pk}")

    def test_a_conversation_opens_its_call_and_follows_it(self):
        chat = self.page
        self.open_conversation(chat)
        with self.context.expect_page() as opened:
            chat.get_by_title("Start or join a call").click()
        call = opened.value
        expect(self.tile(call, "Alice")).to_be_visible()

        banner = chat.get_by_test_id("call-banner")
        messages = chat.locator("#messages-container")
        expect(banner).to_contain_text("1 participant")
        expect(messages.get_by_text("Call started")).to_be_visible()

        # The call goes on in its tab whatever is opened here, and the banner
        # leads back there without loading it again.
        chat.goto(f"{self.live_server_url}/files")
        self.open_conversation(chat)
        me = Participant.objects.get()
        banner.get_by_role("button", name="Return").click()
        self.say(call, "Still here")
        expect(call.get_by_test_id("call-messages")).to_contain_text("Still here")
        self.assertEqual(Participant.objects.get(), me)
        self.assertEqual(self.context.pages, [chat, call])

        with call.expect_event("close"):
            call.get_by_label("Leave call").click()
        expect(banner).to_be_hidden()
        expect(messages.get_by_text("Call ended")).to_be_visible()

    def test_the_other_person_is_offered_to_join(self):
        bob = self.page_of(self.bob)
        self.open_conversation(bob)
        expect(bob.get_by_title("Start or join a call")).to_be_visible()

        self.enter(self.page)
        with bob.context.expect_page() as opened:
            bob.get_by_test_id("call-banner").get_by_role("button", name="Join").click()

        self.assert_plays(opened.value, "Alice", "audio")

    def test_a_choice_about_the_sounds_the_server_refuses_is_put_back(self):
        choice = "**/api/v1/settings/calls/sounds"
        self.page.route(choice, lambda route: route.fulfill(status=400))
        self.open_conversation(self.page)
        self.page.get_by_role("button", name="Preferences").click()
        sounds = self.page.get_by_role("checkbox", name="Call sounds")
        expect(sounds).to_be_checked()

        with self.page.expect_response(choice):
            sounds.click()

        expect(sounds).to_be_checked()
