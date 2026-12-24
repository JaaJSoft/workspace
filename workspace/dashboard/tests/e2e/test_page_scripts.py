"""E2E: what the dashboard's own scripts put on the page.

The greeting follows the hour of the user's configured zone, the usage popover
counts up and fills its storage bar, and a preference toggle outlives the page.

Skipped unless E2E=1.
"""

from __future__ import annotations

import datetime
from unittest.mock import patch

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.users.services.settings import get_setting, set_setting

# Evening in the browser (UTC), already the next morning in Tokyo.
BROWSER_NOW = datetime.datetime(2026, 11, 28, 21, 0, tzinfo=datetime.UTC)


class DashboardPageScriptsTests(PlaywrightTestCase):
    CONTEXT_OPTIONS = {"timezone_id": "UTC", "locale": "en-US"}

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="scripts")
        self.user.first_name = "Zoé O'Neil"
        self.user.save(update_fields=["first_name"])

    def tearDown(self):
        super().tearDown()
        cache.clear()

    def _open_dashboard(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/")

    def test_the_greeting_follows_the_configured_zone(self):
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self.page.clock.set_fixed_time(BROWSER_NOW)
        self._open_dashboard()
        expect(self.page.locator("h1")).to_have_text("Good morning, Zoé O'Neil.")

    def test_the_greeting_is_in_the_users_language(self):
        set_setting(self.user, "core", "timezone", "UTC")
        set_setting(self.user, "core", "language", "fr")
        self.page.clock.set_fixed_time(BROWSER_NOW)
        self._open_dashboard()
        expect(self.page.locator("h1")).to_have_text("Bonsoir, Zoé O'Neil.")

    @patch("workspace.files.services.storage_gauge.effective_quota", return_value=1000)
    @patch(
        "workspace.files.services.storage_gauge.personal_breakdown",
        return_value=(420, 0),
    )
    @patch("workspace.core.services.activity.get_usage_stats")
    def test_the_usage_popover_counts_up_and_fills_the_bar(self, stats, *_):
        stats.return_value = {
            "mail": {"total_messages": 1234, "unread_messages": 0, "total_accounts": 1}
        }
        self._open_dashboard()
        self.page.get_by_role("button", name="Workspace usage").click()
        expect(self.page.locator('[data-usage-count="1234"]')).to_have_text("1,234")
        fill = self.page.locator("[data-storage-fill]")
        share = """el => Math.round(
            100 * el.firstElementChild.getBoundingClientRect().width
            / el.parentElement.getBoundingClientRect().width)"""
        fill.evaluate(
            "el => Promise.all(el.getAnimations().map((fill) => fill.finished))"
        )
        self.assertEqual(fill.evaluate(share), 42)

    def test_a_hidden_app_stays_hidden_after_a_reload(self):
        self._open_dashboard()
        grid = self.page.locator("#dashboard-modules-grid")
        tile = grid.locator('a[href="/notes"]')
        expect(tile).to_have_count(1)

        self.page.get_by_role("button", name="Dashboard preferences").click()
        toggle = (
            self.page.locator("#dashboard-preferences-panel label")
            .filter(has_text="Notes")
            .get_by_role("checkbox")
        )
        toggle.uncheck()
        expect(tile).to_have_count(0)
        cache.clear()
        self.assertIn("notes", get_setting(self.user, "dashboard", "hidden_modules"))

        self.page.reload()
        expect(grid).to_be_visible()
        expect(tile).to_have_count(0)
