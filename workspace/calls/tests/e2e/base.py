"""A call between real browsers: a context per person, each with a stream of
their own, which is what carries the signals of a call."""

from django.core.cache import cache
from django.test import override_settings
from playwright.sync_api import expect

from workspace.chat.services.conversations import start_conversation
from workspace.common.tests.e2e.base import FAKE_MEDIA, PlaywrightTestCase

# Time passes in what plays. A video waits for its first picture.
PLAYS = "(media) => media.currentTime > 0"


# The browsers are on this machine: there is nobody to ask for a way through.
@override_settings(CHAT_CALL_ICE_SERVERS=[])
class CallBrowserTestCase(PlaywrightTestCase):
    BROWSER_ARGS = FAKE_MEDIA
    STUB_GLOBAL_SSE = False
    CONTEXT_OPTIONS = {"permissions": ["microphone", "camera"]}

    def setUp(self):
        super().setUp()
        # It holds who is in which call.
        self.addCleanup(cache.clear)
        self.alice, self.bob = (
            self.create_user(name, first_name=name.title()) for name in ("alice", "bob")
        )
        self.conversation, _created = start_conversation(self.alice, [self.bob])
        self.login_as(self.alice)

    def page_of(self, user):
        """A page in the browser of someone else."""
        context = self.browser.new_context(**self.CONTEXT_OPTIONS)
        self.addCleanup(context.close)
        self.login_as(user, context)
        return context.new_page()

    def enter(self, page):
        """*page* goes to the call, and is in it."""
        page.goto(f"{self.live_server_url}/calls/conversation/{self.conversation.pk}")
        expect(page.get_by_label("Leave call")).to_be_visible()

    def say(self, page, text):
        page.get_by_label("Open the chat").click()
        draft = page.get_by_placeholder("Write a message...")
        draft.fill(text)
        draft.press("Enter")

    def tile(self, page, name):
        return page.get_by_test_id("call-tile").filter(has_text=name)

    def assert_plays(self, page, name, media):
        """*page* plays what comes from *name*, their "audio" or "video"."""
        element = self.tile(page, name).locator(media).element_handle()
        page.wait_for_function(PLAYS, arg=element)
