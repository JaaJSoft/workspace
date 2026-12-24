"""E2E: "Shared by me" lists what the user handed out and takes it back."""

from __future__ import annotations

from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import FileShare, FileShareLink
from workspace.files.services import tree
from workspace.files.services.sharing import create_share_link, share_file


class SharedByMeTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.bob = self.create_user(username="bob")
        self.file = tree.create_file(
            self.owner, "report.txt", content=ContentFile(b"hello", name="report.txt")
        )
        self.share = share_file(
            self.file,
            target_user=self.bob,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.owner,
        )[0]
        self.link = create_share_link(self.file, acting_user=self.owner)
        self.expired = create_share_link(
            self.file,
            acting_user=self.owner,
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.login_as(self.owner)

    def confirm(self):
        self.page.locator("dialog[open]").get_by_role(
            "button", name="Revoke", exact=True
        ).click()

    def test_everything_is_taken_back_from_the_sidebar_view(self):
        page = self.page
        page.goto(f"{self.live_server_url}/files")
        page.get_by_role("link", name="Shared by me").click()
        share = page.locator(f'[data-share="{self.share.uuid}"]')
        expect(share).to_contain_text("bob")
        expect(page).to_have_url(f"{self.live_server_url}/files/shared-by-me")

        with page.expect_response(f"**/api/v1/files/shares/{self.share.uuid}"):
            share.get_by_label("Permission").select_option("rw")
        self.share.refresh_from_db()
        self.assertEqual(self.share.permission, "rw")

        page.get_by_role("button", name="Revoke expired links").click()
        self.confirm()
        expect(page.locator(f'[data-share-link="{self.expired.uuid}"]')).to_have_count(
            0
        )
        expect(page.get_by_role("button", name="Revoke expired links")).to_have_count(0)
        link = page.locator(f'[data-share-link="{self.link.uuid}"]')
        link.get_by_role("button", name="Revoke link").click()
        self.confirm()
        expect(link).to_have_count(0)
        # Rendered again by the swaps, from what was saved.
        expect(share.get_by_label("Permission")).to_have_value("rw")
        share.get_by_role("button", name="Revoke access").click()
        self.confirm()
        expect(page.get_by_text("Nothing shared yet")).to_be_visible()

        self.assertFalse(FileShare.objects.exists())
        self.assertFalse(FileShareLink.objects.exists())

    def test_the_lists_are_filtered_as_the_user_types(self):
        page = self.page
        address = f"{self.live_server_url}/files/shared-by-me"
        page.goto(address)
        share = page.locator(f'[data-share="{self.share.uuid}"]')
        link = page.locator(f'[data-share-link="{self.link.uuid}"]')
        field = page.get_by_role("searchbox", name="Filter by file or person")

        field.press_sequentially("bo")
        expect(link).to_have_count(0)
        expect(share).to_be_visible()
        expect(page).to_have_url(f"{address}?q=bo")
        # The swap took neither the focus nor the text.
        page.keyboard.type("x")
        expect(field).to_have_value("box")
        expect(page.get_by_text("No matching items")).to_be_visible()

        page.reload()
        expect(field).to_have_value("box")
        field.fill("")
        expect(link).to_be_visible()
        expect(share).to_be_visible()
        expect(page).to_have_url(address)

    def test_the_filter_hides_while_nothing_is_shared(self):
        FileShare.objects.all().delete()
        FileShareLink.objects.exclude(pk=self.link.pk).delete()
        page = self.page
        page.goto(f"{self.live_server_url}/files/shared-by-me")
        field = page.get_by_role("searchbox", name="Filter by file or person")
        expect(field).to_be_visible()

        page.get_by_role("button", name="Revoke link").click()
        self.confirm()

        expect(page.get_by_text("Nothing shared yet")).to_be_visible()
        expect(field).to_be_hidden()

    def test_a_file_opens_over_the_view_and_closes_back_on_it(self):
        page = self.page
        page.goto(f"{self.live_server_url}/files/shared-by-me")
        page.locator(f'[data-share="{self.share.uuid}"]').get_by_role(
            "link", name="report.txt"
        ).click()
        expect(page).to_have_url(
            f"{self.live_server_url}/files/shared-by-me?open={self.file.uuid}"
        )

        page.keyboard.press("Escape")

        expect(page).to_have_url(f"{self.live_server_url}/files/shared-by-me")
        expect(page.locator(f'[data-share="{self.share.uuid}"]')).to_be_visible()
