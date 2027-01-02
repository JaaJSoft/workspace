"""The What's new dialog: what it does when its content does not load, and how
it marks a version as read while it is open."""

from unittest.mock import patch

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.core import changelog
from workspace.core.setting_keys import CHANGELOG_LAST_SEEN_VERSION, MODULE
from workspace.users.services.settings import set_setting

ENTRIES = [
    {"version": "0.20.0", "title": "Latest", "html": "<p>new</p>"},
    {"version": "0.19.0", "title": "Older", "html": "<p>old</p>"},
]


class ChangelogDialogTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(changelog, "get_changelog_entries", return_value=ENTRIES)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = self.create_user(username="alice")
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/")
        self.dialog = self.page.locator("#changelog-dialog")
        self.failure = self.dialog.get_by_text("Couldn't load what's new.")
        self.latest = self.dialog.locator('[data-cl-version="0.20.0"]')

    def _open(self):
        self.page.evaluate("window.dispatchEvent(new CustomEvent('changelog-open'))")

    def _close(self):
        self.page.evaluate("document.getElementById('changelog-dialog').close()")

    def _assert_reopening_recovers(self, fail):
        self.page.route("**/changelog", fail)
        self._open()
        expect(self.failure).to_be_visible()
        self._close()

        self.page.unroute("**/changelog")
        self._open()
        expect(self.latest).to_be_visible()
        expect(self.failure).to_have_count(0)

    def test_reopening_retries_after_a_server_error(self):
        self._assert_reopening_recovers(
            lambda route: route.fulfill(status=500, body="<h1>500</h1>")
        )

    def test_reopening_retries_after_a_lost_network(self):
        self._assert_reopening_recovers(lambda route: route.abort())

    def test_the_retry_button_loads_the_versions(self):
        self.page.route("**/changelog", lambda route: route.abort())
        self._open()
        expect(self.failure).to_be_visible()

        self.page.unroute("**/changelog")
        self.dialog.get_by_role("button", name="Retry").click()
        expect(self.latest).to_be_visible()
        expect(self.failure).to_have_count(0)

    def test_a_version_read_on_screen_says_so(self):
        set_setting(self.user, MODULE, CHANGELOG_LAST_SEEN_VERSION, "0.18.0")
        self._open()
        link = self.dialog.locator('[data-cl-jump="0.19.0"]')
        expect(link).to_have_attribute("title", "New to you")
        link.click()
        expect(link).to_have_attribute("title", "Already read")
