"""E2E: a contact's photo is cropped in the panel, then shown in it."""

from __future__ import annotations

import io

from PIL import Image
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.people.models import Person


def _png_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (120, 80), (40, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


class ContactPhotoTests(PlaywrightTestCase):
    def test_a_photo_is_cropped_and_saved(self):
        user = self.create_user(username="alice")
        Person.objects.create(owner=user, display_name="Bob Martin")
        self.login_as(user)
        self.page.goto(f"{self.live_server_url}/people")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self.page.locator("#person-list a", has_text="Bob Martin").click()

        panel = self.page.locator("#person-panel")
        panel.locator('input[type="file"]').set_input_files(
            {"name": "bob.png", "mimeType": "image/png", "buffer": _png_bytes()}
        )
        dialog = panel.locator("dialog[open]")
        expect(dialog.locator("cropper-selection")).to_be_visible()
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/avatar")
        ) as response:
            dialog.get_by_role("button", name="Save").click()

        self.assertTrue(response.value.ok, response.value.text())
        expect(dialog).to_have_count(0)
        expect(panel.locator("user-avatar img").first).to_be_visible()
