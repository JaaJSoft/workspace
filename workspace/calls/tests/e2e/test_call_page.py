"""E2E: the page of a call, in the browsers of those who are in it."""

from playwright.sync_api import expect

from .base import CallBrowserTestCase


class CallPageTests(CallBrowserTestCase):
    def setUp(self):
        super().setUp()
        self.enter(self.page)

    def bob_comes_in(self):
        page = self.page_of(self.bob)
        self.enter(page)
        return page

    def test_people_hear_and_see_each_other(self):
        waiting = self.page.get_by_text("Waiting for others to join...")
        expect(waiting).to_be_visible()

        bob = self.bob_comes_in()

        expect(waiting).to_be_hidden()
        self.assert_plays(self.page, "Bob", "audio")
        self.assert_plays(bob, "Alice", "audio")

        # One page made the connection and the other took it: a camera is seen
        # from either end.
        for page in (self.page, bob):
            page.get_by_label("Turn camera on").click()
        self.assert_plays(self.page, "Bob", "video")
        self.assert_plays(bob, "Alice", "video")

    def test_whoever_turns_their_microphone_off_is_described_so(self):
        bob = self.bob_comes_in()
        tile = self.tile(self.page, "Bob")
        expect(tile).to_have_accessible_description("")

        bob.get_by_label("Mute").click()

        expect(tile).to_have_accessible_description("Microphone off")

    def test_a_screen_takes_the_place_of_the_camera_and_is_shown_large(self):
        bob = self.bob_comes_in()
        self.page.get_by_label("Turn camera on").click()
        self.assert_plays(bob, "Alice", "video")

        self.page.get_by_label("Share screen").click()

        screen, own = (
            self.tile(bob, name).element_handle() for name in ("Alice", "Bob")
        )
        bob.wait_for_function(
            "([screen, own]) => screen.offsetWidth > 5 * own.offsetWidth",
            arg=[screen, own],
        )
        self.assert_plays(bob, "Alice", "video")

        self.page.get_by_label("Stop sharing").click()
        expect(self.tile(bob, "Alice").locator("video")).to_be_hidden()

    def test_a_message_reaches_everyone_in_the_call(self):
        bob = self.bob_comes_in()

        self.say(bob, "Hello <b>Alice</b>")

        opener = self.page.get_by_label("Open the chat")
        expect(opener).to_have_text("1")
        opener.click()
        for page in (self.page, bob):
            messages = page.get_by_test_id("call-messages")
            expect(messages).to_contain_text("Hello <b>Alice</b>")

    def test_a_tab_that_is_closed_leaves_the_call(self):
        bob = self.bob_comes_in()
        expect(self.tile(self.page, "Bob")).to_be_visible()

        bob.close(run_before_unload=True)

        expect(self.tile(self.page, "Bob")).to_have_count(0)

    def test_a_second_page_takes_the_place_of_the_first(self):
        second = self.context.new_page()
        self.enter(second)

        expect(self.page.get_by_text("You are no longer in the call")).to_be_visible()
        self.page.get_by_role("button", name="Join again").click()

        expect(self.tile(self.page, "Alice")).to_be_visible()
        expect(second.get_by_text("You are no longer in the call")).to_be_visible()

    def test_the_connection_test_calls_through_the_server(self):
        self.page.get_by_label("Connection diagnostic").click()

        dialog = self.page.get_by_role("dialog")
        expect(dialog).to_contain_text("Connected end-to-end through the server.")
        expect(dialog).to_contain_text("Calls should work")
        bar = dialog.get_by_role("progressbar").element_handle()
        self.page.wait_for_function("(bar) => bar.value > 0", arg=bar)
