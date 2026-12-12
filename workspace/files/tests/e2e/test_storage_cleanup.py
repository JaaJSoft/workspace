"""E2E cover for the storage analysis dialog: ticking files, acting on them
from the bar, and keeping one copy of each duplicate in one click.

The JS tests pin what the dialog sends; this checks that a rendered dialog
offers the actions and that the operations land. Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File
from workspace.files.services import tree


class StorageCleanupTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="tidy")
        self.backup = tree.create_folder(self.user, "Backup")
        body = b"the same bytes" * 2000
        self.original = tree.create_file(
            self.user, "report.pdf", content=ContentFile(body, name="report.pdf")
        )
        self.copy = tree.create_file(
            self.user,
            "report.pdf",
            parent=self.backup,
            content=ContentFile(body, name="report.pdf"),
        )
        self.big = tree.create_file(
            self.user, "big.bin", content=ContentFile(b"x" * 90000, name="big.bin")
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/files?storage=root")
        self.dialog = self.page.locator("dialog[open] .modal-box")
        expect(self.dialog.locator("#storage-analysis")).to_contain_text("big.bin")

    def _live_names(self):
        return sorted(
            File.objects.filter(
                node_type=File.NodeType.FILE, deleted_at__isnull=True
            ).values_list("path", flat=True)
        )

    def test_ticked_files_go_to_the_trash_from_the_bar(self):
        row = self.dialog.locator(f'[data-select="largest"][data-uuid="{self.big.pk}"]')
        row.locator('input[type="checkbox"]').check()

        expect(self.dialog).to_contain_text("1 file selected")
        trash = self.dialog.get_by_role("button", name="Move to trash")
        expect(trash).to_be_enabled()
        trash.click()
        self.page.locator("#app-dialog-confirm-ok").click()

        expect(row).to_be_hidden()
        expect(self.dialog.get_by_role("button", name="Empty trash")).to_be_visible()
        self.assertEqual(self._live_names(), ["Backup/report.pdf", "report.pdf"])

    def test_one_click_keeps_the_oldest_copy_of_each_duplicate(self):
        self.dialog.get_by_role("button", name="Trash the copies").click()
        self.page.locator("#app-dialog-confirm-ok").click()

        expect(self.dialog).to_contain_text("no identical files")
        self.assertEqual(self._live_names(), ["big.bin", "report.pdf"])

    def test_the_copy_picked_is_the_one_kept(self):
        group = self.dialog.locator("li.rounded-lg").filter(
            has_text="Backup/report.pdf"
        )
        group.locator(f'[data-uuid="{self.copy.pk}"] input[type="radio"]').check()
        group.get_by_role("button", name="Trash the other copy").click()
        self.page.locator("#app-dialog-confirm-ok").click()

        expect(self.dialog).to_contain_text("no identical files")
        self.assertEqual(self._live_names(), ["Backup/report.pdf", "big.bin"])
