"""E2E: the folder picker asked for one of the user's own folders.

What it offers is worked out in the dialog's inline Alpine component, which
only a browser runs.
"""

from __future__ import annotations

from django.contrib.auth.models import Group
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services import tree


class PersonalFolderPickerTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user("picker")
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        tree.create_folder(self.user, "Family", group=family)
        self.folder = tree.create_folder(self.user, "Memos")
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/")
        self.page.evaluate(
            "document.querySelectorAll('dialog[open]').forEach(d => d.close())"
        )

    def _pick(self, options):
        # Not awaited: it resolves when the visitor picks.
        self.page.evaluate(
            "options => { window.picked = undefined;"
            " AppDialog.folderPicker(options).then(f => { window.picked = f; }); }",
            options,
        )
        dialog = self.page.locator("#app-dialog-picker")
        expect(dialog.get_by_role("button", name="Memos")).to_be_visible()
        return dialog, dialog.get_by_role("button", name="Select", exact=True)

    def test_only_a_personal_folder_can_be_picked(self):
        dialog, select = self._pick({"personalOnly": True})

        expect(select).to_be_disabled()
        expect(dialog.get_by_text("Open a folder to select it")).to_be_visible()
        expect(dialog.get_by_role("combobox")).to_be_hidden()

        dialog.get_by_role("button", name="Memos").click()
        expect(select).to_be_enabled()
        select.click()

        self.page.wait_for_function("window.picked !== undefined")
        self.assertEqual(
            self.page.evaluate("window.picked"),
            {"uuid": str(self.folder.pk), "name": "Memos"},
        )

    def test_any_place_can_be_picked_otherwise(self):
        dialog, select = self._pick({})

        expect(dialog.get_by_role("combobox")).to_be_visible()
        select.click()

        self.page.wait_for_function("window.picked !== undefined")
        self.assertIsNone(self.page.evaluate("window.picked.uuid"))
