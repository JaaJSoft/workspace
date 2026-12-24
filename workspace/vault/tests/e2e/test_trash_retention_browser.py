"""Choosing how long the trash keeps its entries, from the Preferences panel."""

from datetime import timedelta

from django.utils import timezone
from playwright.sync_api import expect

from workspace.users.models import UserSetting
from workspace.vault.models import VaultEntry
from workspace.vault.tests.e2e.test_browser import SIDEBAR, VaultBrowserCase


class TrashRetentionWalk(VaultBrowserCase):
    def _stored(self):
        return list(
            UserSetting.objects.filter(
                user=self.user, module="vault", key="trash_retention_days"
            ).values_list("value", flat=True)
        )

    def test_a_retention_is_chosen_turned_down_and_shown_on_the_trash(self):
        self._open_vault()
        self._create_entry("Old login", "ada", "s3cret-value")
        self.page.locator("[data-testid=entry-list]").get_by_text(
            "Old login"
        ).wait_for()
        VaultEntry.objects.update(deleted_at=timezone.now() - timedelta(days=10.5))
        self.page.reload()
        self._unlock()
        self.page.locator(SIDEBAR).get_by_role("button", name="Trash").click()
        row = self.page.locator("[data-testid=entry-list] tbody tr")
        expect(row).to_have_count(1)
        countdown = row.get_by_test_id("trash-countdown")
        expect(countdown).to_be_hidden()

        preferences = self.page.locator(SIDEBAR).get_by_role(
            "button", name="Preferences"
        )
        preferences.click()
        retention = self.page.locator("#vault-trash-retention")
        expect(retention).to_have_value("")

        # Already past seven days: asked first, and "no" leaves it on Never.
        retention.select_option("7")
        dialog = self.page.locator("#app-dialog-confirm")
        expect(dialog).to_contain_text("1 entry has already been in the trash")
        dialog.locator("#app-dialog-confirm-cancel").click()
        expect(retention).to_have_value("")
        expect(countdown).to_be_hidden()
        self.assertEqual(self._stored(), [])

        # The click in the dialog was one outside the panel, which closed it.
        expect(retention).to_be_hidden()
        preferences.click()
        with self.page.expect_response("**/api/v1/settings/vault/*"):
            retention.select_option("30")
        expect(countdown).to_have_text("20 days left")
        expect(dialog).to_be_hidden()
        self.assertEqual(self._stored(), [30])

        with self.page.expect_response("**/api/v1/settings/vault/*"):
            retention.select_option("")
        expect(countdown).to_be_hidden()
        self.assertEqual(self._stored(), [])
