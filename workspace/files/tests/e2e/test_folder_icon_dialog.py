"""E2E: a folder's icon and color, changed from its context menu.

Skipped unless E2E=1.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services import tree


class FolderIconDialogTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="icons")
        self.folder = tree.create_folder(self.user, "Holiday", icon="book")
        self.login_as(self.user)

    def test_the_menu_opens_the_picker_on_the_folder_and_saves_the_choice(self):
        with self.page.expect_response(
            lambda r: "/api/v1/files/available-actions" in r.url
        ):
            self.page.goto(f"{self.live_server_url}/files")
        row = self.page.locator(f'#listing-items [data-uuid="{self.folder.uuid}"]')
        row.first.click(button="right")
        self.page.locator("text=Change icon >> visible=true").first.click()

        dialog = self.page.locator("#folder-icon-dialog")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("Holiday")
        # The preview starts on the folder's own icon.
        expect(dialog.locator('[x-ref="previewIcon"] svg.lucide-book')).to_be_visible()

        with self.page.expect_response(
            lambda r: (
                r.request.method == "PATCH"
                and f"/api/v1/files/{self.folder.uuid}" in r.url
            )
        ):
            dialog.locator('button[title="camera"]').click()
        expect(
            dialog.locator('[x-ref="previewIcon"] svg.lucide-camera')
        ).to_be_visible()

        dialog.get_by_role("button", name="Done").click()
        expect(dialog).to_be_hidden()
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.icon, "camera")
        expect(row.first.locator("svg.lucide-camera")).to_be_visible()
