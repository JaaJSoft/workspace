"""E2E: the README above a listing folds, leaves the listing in sight, and
follows the file while the folder stays open."""

from __future__ import annotations

from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileShareLink
from workspace.files.services import tree

README = "#folder-readme"
EDITOR = f"{README} .milkdown .ProseMirror"
UNSAFE = """before

<script>window.ran = true</script>

<img src="x" onerror="window.ran = true">

<div x-data x-init="window.ran = true">boo</div>

[link](javascript:window.ran=true) [web](https://example.com)
"""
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

    def test_it_reads_as_in_the_viewer_and_cannot_be_edited(self):
        self._write(
            "README.md", "# Title\n\n**bold**\n\n| a |\n|---|\n| 1 |\n\n- [x] done\n"
        )
        self._open()
        editor = self.page.locator(EDITOR)
        expect(editor.locator("h1")).to_have_text("Title")
        expect(editor.locator("strong")).to_have_text("bold")
        expect(editor.locator("td")).to_have_text("1")
        expect(editor).to_contain_text("done")
        expect(editor).to_have_attribute("contenteditable", "false")

    def test_a_short_one_takes_the_room_of_its_text(self):
        self._write("README.md", "One line.")
        self._open()
        expect(self.page.locator(EDITOR)).to_have_text("One line.")
        height = self.page.locator(EDITOR).bounding_box()["height"]
        self.assertGreater(height, 15)
        self.assertLess(height, 100)

    def test_markup_that_could_run_is_text(self):
        self._write("README.md", UNSAFE)
        self._open()
        editor = self.page.locator(EDITOR)
        expect(editor).to_contain_text("<script>window.ran = true</script>")
        expect(editor.locator("script, [onerror], [x-init]")).to_have_count(0)
        expect(editor.locator('a[href^="javascript"]')).to_have_count(0)
        expect(editor.locator('a[href="https://example.com"]')).to_have_count(1)
        editor.locator("a", has_text="link").click()
        self.assertIsNone(self.page.evaluate("window.ran ?? null"))

    def test_it_stays_when_its_file_is_opened_over_it_and_closed(self):
        self._write("README.md", "# Conventions")
        self._open()
        expect(self.page.locator(f"{EDITOR} h1")).to_be_visible()
        self.page.locator("#listing-items [data-uuid]", has_text="README.md").dblclick()
        expect(self.page.locator(".milkdown .ProseMirror")).to_have_count(2)
        self.page.keyboard.press("Escape")
        expect(self.page.locator(".milkdown .ProseMirror")).to_have_count(1)
        expect(self.page.locator(f"{EDITOR} h1")).to_be_visible()

    def test_a_folder_opened_from_the_listing_shows_its_own(self):
        errors = []
        self.page.on(
            "console", lambda m: errors.append(m.text) if m.type == "error" else None
        )
        sub = tree.create_folder(self.owner, "Annex", parent=self.folder)
        tree.create_file(
            self.owner,
            "README.md",
            parent=sub,
            content=ContentFile(b"# The annex", name="README.md"),
            mime_type="text/markdown",
        )
        self._write("README.md", "# Conventions")
        self._open()
        # Whether or not the first editor had time to load.
        self.page.locator(f'#listing-items [data-uuid="{sub.uuid}"]').dblclick()
        expect(self.page.locator(f"{EDITOR} h1")).to_have_text("The annex")
        self.assertEqual([e for e in errors if "Milkdown" in e], [])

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

    def test_its_button_opens_the_editor_and_the_box_follows_what_was_saved(self):
        self._write("README.md", "# Conventions")
        self._open()
        button = self.page.locator(f"{README} [data-readme-open]")
        expect(button).to_have_text("Edit")
        button.click()

        viewer = self.page.locator("[data-file-viewer-inline]")
        expect(viewer.locator("h3")).to_have_text("README.md")
        typed = viewer.locator(".ProseMirror h1")
        expect(viewer.locator(".ProseMirror")).to_have_attribute(
            "contenteditable", "true"
        )
        typed.click()
        self.page.keyboard.press("End")
        self.page.keyboard.type(" of the house")
        with self.page.expect_response(lambda r: r.request.method == "PUT"):
            self.page.keyboard.press("Control+s")
        self.page.keyboard.press("Escape")

        expect(viewer).to_be_hidden()
        expect(self.page.locator(f"{EDITOR} h1")).to_have_text(
            "Conventions of the house"
        )
        # The button did not fold the box it sits on.
        expect(self.page.locator(f"{README} details")).to_have_attribute("open", "")

    def test_the_focus_stays_on_the_file_when_its_row_is_rendered_again(self):
        readme = self._write("README.md", "# Conventions")
        self._open()
        row = self.page.locator(f'#listing-items [data-uuid="{readme.uuid}"]')
        row.evaluate("(row) => { row.dataset.before = ''; }")
        self.page.locator(f"{README} [data-readme-open]").click()
        viewer = self.page.locator("[data-file-viewer-inline]")
        viewer.locator(".ProseMirror h1").click()
        self.page.keyboard.type("House ")
        with self.page.expect_response(lambda r: r.request.method == "PUT"):
            self.page.keyboard.press("Control+s")
        self.page.keyboard.press("Escape")

        expect(self.page.locator("#listing-items [data-before]")).to_have_count(0)
        expect(row.locator("[data-viewer-focus]")).to_be_focused()

    def test_a_visitor_of_the_public_link_opens_the_file_and_comes_back(self):
        self._write("README.md", "# Conventions")
        link = FileShareLink.objects.create(file=self.folder, created_by=self.owner)
        self.page.goto(f"{self.live_server_url}/files/shared/{link.token}")
        button = self.page.locator(f"{README} [data-readme-open]")
        expect(button).to_have_text("Open")
        button.click()
        expect(self.page.locator("#shared-content h1").first).to_have_text("README.md")
        expect(self.page.locator(README)).to_have_count(0)
        self.page.go_back()
        expect(self.page.locator(f"{EDITOR} h1")).to_have_text("Conventions")
