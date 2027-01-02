"""E2E: the sidebar, its dialogs and the list follow what was just changed.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File


class NotesSidebarInStepTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="note-step")
        self.login_as(self.user)
        self.title = self.page.locator('h3[x-text="viewTitle"]:visible')

    def _folder(self, name, parent=None):
        return File.objects.create(
            owner=self.user, name=name, parent=parent, node_type=File.NodeType.FOLDER
        )

    def _note(self, name, parent):
        return File.objects.create(
            owner=self.user,
            parent=parent,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
            type="markdown",
            content=ContentFile(b"- milk\n", name=name),
        )

    def _visit(self, query=""):
        self.page.goto(f"{self.live_server_url}/notes{query}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def test_a_group_that_got_its_folder_leaves_the_dialog(self):
        for name in ("Board", "Team"):
            self.user.groups.add(Group.objects.create(name=name))
        self._visit()
        dialog = self.page.locator("#create-group-folder-dialog")
        options = dialog.locator("option:not([disabled])")
        open_dialog = self.page.get_by_title("Create group folder")

        open_dialog.click()
        expect(options).to_have_text(["Board", "Team"])
        dialog.locator("select").select_option(label="Board")
        dialog.get_by_role("button", name="Create", exact=True).click()

        expect(dialog).to_be_hidden()
        expect(options).to_have_text(["Team"])
        open_dialog.click()
        expect(dialog.locator("select")).to_have_value("")
        dialog.locator("select").select_option(label="Team")
        dialog.get_by_role("button", name="Create", exact=True).click()
        expect(open_dialog).to_have_count(0)

    def test_trashing_a_folder_leaves_the_one_shown_inside_it(self):
        outer = self._folder("Outer")
        inner = self._folder("Inner", outer)
        note = self._note("Plan.md", inner)
        self._visit(f"?view=folder&folder={inner.uuid}&file={note.uuid}")
        expect(self.title).to_have_text("Inner")
        row = self.page.locator(f'button[data-note-uuid="{note.uuid}"]')
        expect(row).to_be_visible()

        self.page.locator("#notes-sidebar a", has_text="Outer").click(button="right")
        self.page.get_by_text("Delete", exact=True).locator("visible=true").click()
        self.page.get_by_role("button", name="Move to trash").click()

        expect(self.title).to_have_text("My Notes")
        expect(row).to_have_count(0)
        expect(self.page.locator('input[x-ref="noteTitle"]')).to_be_hidden()
        expect(self.page.locator("#notes-sidebar a", has_text="Outer")).to_have_count(0)

    def test_a_note_created_from_the_graph_is_shown(self):
        self._visit("?view=graph")
        expect(self.page.locator('[x-ref="graphCanvas"] canvas')).to_be_visible()

        self.page.keyboard.press("n")
        self.page.get_by_placeholder("My note").fill("Idea")
        self.page.get_by_role("button", name="Create", exact=True).click()

        expect(self.page.locator('input[x-ref="noteTitle"]')).to_have_value("Idea")
        expect(self.title).to_have_text("My Notes")
        expect(self.page.locator("button[data-note-uuid]")).to_have_count(1)

    def test_the_graph_clicked_again_keeps_the_filter_it_shows(self):
        graph = "**/api/v1/files/graph**"
        with self.page.expect_response(graph):
            self._visit("?view=graph")
        kind = self.page.locator('select[x-model="graphKind"]')
        with self.page.expect_response(graph):
            kind.select_option("favorite")

        with self.page.expect_request(graph) as again:
            self.page.locator("#notes-sidebar").get_by_text("Graph", exact=True).click()

        self.assertIn("favorite=true", again.value.url)
        expect(kind).to_have_value("favorite")
