"""End-to-end tests for the chat layout on a phone.

Below ``lg`` the conversation list and the open conversation take turns on the
whole screen, the way a phone messaging app does. The list used to stay the
64px icon rail there, avatars without names beside a "Welcome to Chat" pane
that told the user to pick a conversation from a sidebar they could not read.

The desktop collapse preference does not apply to a phone: whatever it says,
the list paints at the full width of the screen from the first frame, before
deferred Alpine binds anything, and a deep link to a conversation never paints
the list at all.

Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.chat.models import Conversation, ConversationMember
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core.setting_keys import SIDEBAR_COLLAPSED
from workspace.users.services.settings import set_setting

MOBILE_VIEWPORT = {"width": 375, "height": 667}
DESKTOP_VIEWPORT = {"width": 1280, "height": 900}
RAIL_WIDTH = 64

# Every distinct width the list is painted at, "hidden" while its drawer is
# not displayed. Installed before any document script runs, so it sees the
# frames painted before Alpine (loaded with `defer`) binds.
SAMPLER = """
window.__listWidths = [];
(function sample() {
  const aside = document.querySelector('.drawer-side aside');
  if (aside) {
    const shown = getComputedStyle(aside.closest('.drawer-side')).display !== 'none';
    const width = shown ? Math.round(aside.getBoundingClientRect().width) : 'hidden';
    const widths = window.__listWidths;
    if (widths[widths.length - 1] !== width) widths.push(width);
  }
  if (performance.now() < 5000) requestAnimationFrame(sample);
})();
"""


class ChatMobileLayoutTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="viewer", password="pass12345")
        peer = self.create_user(username="peer-alpha")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(conversation=self.conversation, user=peer)
        self.context.add_init_script(SAMPLER)
        self.page.set_viewport_size(MOBILE_VIEWPORT)
        self.login_as(self.user)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _aside(self):
        return self.page.locator(".drawer-side aside")

    def _row(self):
        return self.page.locator(f'[data-conversation-row="{self.conversation.uuid}"]')

    def _expect_list_width(self, width):
        # The aside animates its width, so wait for it to settle.
        self.page.wait_for_function(
            "(w) => Math.round(document.querySelector('.drawer-side aside')"
            ".getBoundingClientRect().width) === w",
            arg=width,
        )

    def _open(self, path):
        self.page.goto(f"{self.live_server_url}{path}")
        # Long enough for Alpine to bind and for any width transition to end.
        self.page.wait_for_timeout(1200)
        return self.page.evaluate("window.__listWidths")

    def _assert_full_list(self, widths):
        self.assertEqual(widths, [MOBILE_VIEWPORT["width"]])
        expect(self._row().get_by_text("peer-alpha")).to_be_visible()
        expect(self.page.get_by_placeholder("Search conversations")).to_be_visible()
        expect(
            self.page.get_by_role("heading", name="Welcome to Chat")
        ).not_to_be_in_viewport()

    def test_the_list_is_the_whole_screen_with_an_expanded_preference(self):
        set_setting(self.user, "chat", SIDEBAR_COLLAPSED, False)
        self._assert_full_list(self._open("/chat"))

    def test_the_list_is_the_whole_screen_with_a_collapsed_preference(self):
        set_setting(self.user, "chat", SIDEBAR_COLLAPSED, True)
        self._assert_full_list(self._open("/chat"))

    def test_a_deep_link_never_paints_the_list(self):
        widths = self._open(f"/chat/{self.conversation.uuid}")
        self.assertEqual(widths, ["hidden"])
        expect(
            self.page.get_by_role("button", name="Back to conversations")
        ).to_be_visible()

    def test_a_conversation_and_the_list_take_turns(self):
        self._open("/chat")
        self._row().get_by_role("button").first.click()
        back = self.page.get_by_role("button", name="Back to conversations")
        expect(back).to_be_in_viewport()
        expect(self._aside()).to_be_hidden()

        back.click()
        expect(self._aside()).to_be_visible()
        self._expect_list_width(MOBILE_VIEWPORT["width"])

    def test_resizing_follows_the_desktop_preference_and_back(self):
        set_setting(self.user, "chat", SIDEBAR_COLLAPSED, True)
        self._open("/chat")
        name = self._row().get_by_text("peer-alpha")

        self.page.set_viewport_size(DESKTOP_VIEWPORT)
        expect(name).to_be_hidden()
        self._expect_list_width(RAIL_WIDTH)

        self.page.set_viewport_size(MOBILE_VIEWPORT)
        expect(name).to_be_visible()
        self._expect_list_width(MOBILE_VIEWPORT["width"])
