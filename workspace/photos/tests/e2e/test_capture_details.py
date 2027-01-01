"""E2E cover for the Edit date & location dialog: the browser validates its
fields itself, which only a real form shows. Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from datetime import UTC, datetime

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.photos.models import MediaItem
from workspace.photos.tests.images import make_photo

DIALOG = "#capture-details-dialog"


class CaptureDetailsDialogTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="archivist")
        self.photo = make_photo(
            self.user, "print.jpg", datetime(2024, 7, 14, 12, tzinfo=UTC)
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/photos")
        tile = self.page.locator(f"#timeline-grid [data-uuid='{self.photo.uuid}']")
        tile.hover()
        tile.get_by_role("button", name="More actions").click()
        self.page.locator("#photos-context-menu").get_by_role(
            "button", name="Edit date & location"
        ).click()
        self.dialog = self.page.locator(DIALOG)
        self.date_modes = self.dialog.get_by_role("radiogroup", name="Date and time")
        self.days = self.dialog.get_by_label("Days")
        self.date_modes.get_by_role("radio", name="Shift").click()
        self.days.fill("1.5")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_an_invalid_value_in_a_mode_left_behind_does_not_hold_the_save(self):
        self.date_modes.get_by_role("radio", name="Keep").click()
        self.dialog.get_by_role("radiogroup", name="Location").get_by_role(
            "radio", name="Set"
        ).click()
        self.dialog.get_by_label("Coordinates").fill("48.85837, 2.29448")

        self.page.get_by_test_id("capture-details-save").click()

        expect(self.dialog).to_be_hidden()
        item = MediaItem.objects.get(file=self.photo)
        self.assertAlmostEqual(item.latitude, 48.85837, places=4)
        self.assertEqual(item.taken_at, datetime(2024, 7, 14, 12, tzinfo=UTC))

    def test_the_mode_on_screen_is_still_validated(self):
        self.page.get_by_test_id("capture-details-save").click()

        expect(self.dialog).to_be_visible()
        expect(self.days).to_be_focused()
        self.assertFalse(self.days.evaluate("(el) => el.validity.valid"))
