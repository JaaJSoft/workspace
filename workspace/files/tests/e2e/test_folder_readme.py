"""E2E: the README above a listing folds, leaves the listing in sight, and
follows the file while the folder stays open."""

from __future__ import annotations

from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileShareLink
from workspace.files.services import tree

README = "#folder-readme"
LONG = "# Conventions\n\n" + "A paragraph of the house rules.\n\n" * 200


class FolderReadmeTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.folder = tree.create_folder(self.owner, "Docs")
        self._write("other.txt", "text")

    def _write(self, name, text):
        return tree.create_file(
            self.owner,
            name,
            parent=self.folder,
            content=ContentFile(text.encode(), name=name),
            mime_type="text/markdown",
        )

    def _open(self):
        self.login_as(self.owner)
        self.page.goto(f"{self.live_server_url}/files/{self.folder.uuid}")
        expect(self.page.locator("#listing-items [data-uuid]").first).to_be_visible()

    def _refresh(self, node):
        self.page.evaluate(
            "(uuid) => window.dispatchEvent(new CustomEvent('refresh-listing', "
            "{ detail: { uuids: [uuid] } }))",
            str(node.uuid),
        )

    def test_a_long_readme_leaves_the_listing_in_sight_and_folds(self):
        self._write("README.md", LONG)
        self._open()
        expect(self.page.locator(f"{README} h1")).to_have_text("Conventions")
        expect(
            self.page.locator("#listing-items [data-uuid]").first
        ).to_be_in_viewport()

        self.page.locator(f"{README} summary").click()
        expect(self.page.locator(f"{README} h1")).to_be_hidden()

    def test_it_follows_the_file_and_stays_folded_otherwise(self):
        self._open()
        expect(self.page.locator(f"{README} details")).to_have_count(0)

        readme = self._write("README.md", "First words")
        self._refresh(readme)
        expect(self.page.locator(README)).to_contain_text("First words")

        self.page.locator(f"{README} summary").click()
        with self.page.expect_response(lambda r: "nodes=" in r.url):
            self._refresh(readme)
        self.page.wait_for_timeout(300)
        expect(self.page.locator(f"{README} details")).not_to_have_attribute("open", "")

        File.objects.filter(pk=readme.pk).update(name="notes.md", name_key="notes.md")
        self._refresh(readme)
        expect(self.page.locator(f"{README} details")).to_have_count(0)

    def test_a_visitor_of_the_public_link_folds_it_too(self):
        self._write("README.md", LONG)
        link = FileShareLink.objects.create(file=self.folder, created_by=self.owner)
        self.page.goto(f"{self.live_server_url}/files/shared/{link.token}")
        expect(self.page.locator(f"{README} h1")).to_be_visible()
        expect(
            self.page.locator("#shared-listing ul.divide-y > li").first
        ).to_be_in_viewport()
        self.page.locator(f"{README} summary").click()
        expect(self.page.locator(f"{README} h1")).to_be_hidden()
