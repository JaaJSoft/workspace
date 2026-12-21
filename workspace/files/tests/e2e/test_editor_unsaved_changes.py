"""E2E: closing an editor never throws away what was typed in it.

The viewer's close paths (the X, Escape, back) disposed the editor without
asking it anything: the text editor dropped every change not saved with
Ctrl+S, and the markdown editor cancelled the autosave it was about to run,
losing the last seconds of typing.
"""

from __future__ import annotations

from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services import tree

VIEWER = "[data-file-viewer-inline]"
CONFIRM = "#app-dialog-confirm"


class EditorUnsavedChangesTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="typist")
        self.login_as(self.owner)

    def _open(self, name, body, mime_type):
        file_obj = tree.create_file(
            self.owner,
            name,
            content=ContentFile(body, name=name),
            mime_type=mime_type,
        )
        self.page.goto(f"{self.live_server_url}/files?open={file_obj.uuid}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text(name)
        return file_obj, viewer

    def _type_in_text_editor(self, viewer, text):
        expect(viewer.locator(".monaco-editor").first).to_be_visible(timeout=20000)
        viewer.locator(".monaco-editor textarea").first.focus()
        self.page.keyboard.type(text)
        expect(viewer.get_by_text("Modified", exact=True)).to_be_visible()

    def _blob(self, file_obj):
        file_obj.refresh_from_db()
        with file_obj.content.open("rb") as handle:
            return handle.read()

    def test_escape_over_unsaved_text_asks_and_keeping_keeps_the_editor(self):
        file_obj, viewer = self._open("todo.txt", b"buy milk\n", "text/plain")
        self._type_in_text_editor(viewer, "eggs ")

        self.page.keyboard.press("Escape")
        confirm = self.page.locator(CONFIRM)
        expect(confirm).to_be_visible()
        confirm.get_by_role("button", name="Keep editing").click()

        expect(confirm).to_be_hidden()
        expect(viewer.locator(".monaco-editor").first).to_be_visible()
        self.assertIn("open=", self.page.url)
        # The buffer is still there to save.
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ):
            viewer.locator(".monaco-editor textarea").first.focus()
            self.page.keyboard.press("Control+s")
        self.assertEqual(self._blob(file_obj), b"eggs buy milk\n")

    def test_the_close_button_over_unsaved_text_closes_once_discarded(self):
        file_obj, viewer = self._open("todo.txt", b"buy milk\n", "text/plain")
        self._type_in_text_editor(viewer, "eggs ")

        viewer.get_by_role("button", name="Close").first.click()
        confirm = self.page.locator(CONFIRM)
        expect(confirm).to_be_visible()
        confirm.get_by_role("button", name="Discard changes").click()

        expect(viewer.locator(".monaco-editor")).to_have_count(0)
        self.assertNotIn("open=", self.page.url)
        self.assertEqual(self._blob(file_obj), b"buy milk\n")

    def test_closing_saved_text_asks_nothing(self):
        _file_obj, viewer = self._open("todo.txt", b"buy milk\n", "text/plain")
        expect(viewer.locator(".monaco-editor").first).to_be_visible(timeout=20000)

        self.page.keyboard.press("Escape")

        expect(viewer.locator(".monaco-editor")).to_have_count(0)
        expect(self.page.locator(CONFIRM)).to_be_hidden()

    def test_markdown_closed_right_after_typing_saves_the_last_words(self):
        file_obj, viewer = self._open("draft.md", b"# Draft\n\nText\n", "text/markdown")
        editor = viewer.locator(".ProseMirror").first
        expect(editor).to_be_visible(timeout=20000)

        editor.click()
        self.page.keyboard.press("Control+End")
        self.page.keyboard.type(" more")
        # Well inside the 2s autosave debounce.
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ) as saved:
            self.page.keyboard.press("Escape")

        self.assertEqual(saved.value.status, 200)
        expect(viewer.locator(".ProseMirror")).to_have_count(0)
        expect(self.page.locator(CONFIRM)).to_be_hidden()
        self.assertIn(b"Text more", self._blob(file_obj))

    def _type_in_markdown(self, viewer, text):
        editor = viewer.locator(".ProseMirror").first
        expect(editor).to_be_visible(timeout=20000)
        editor.click()
        self.page.keyboard.press("Control+End")
        self.page.keyboard.type(text)

    def test_closing_markdown_during_a_save_waits_for_it(self):
        """A second Ctrl+S while the first is under way must not make the
        close forget the first and report the changes as lost."""
        file_obj, viewer = self._open("draft.md", b"# Draft\n\nText\n", "text/markdown")
        held = []

        def hold_first_save(route):
            if route.request.method == "PUT" and not held:
                held.append(route)
            else:
                route.continue_()

        self.page.route("**/content", hold_first_save)
        self._type_in_markdown(viewer, " more")
        with self.page.expect_request(lambda r: r.method == "PUT"):
            self.page.keyboard.press("Control+s")
        self.page.keyboard.press("Control+s")
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(300)
        held[0].continue_()

        expect(viewer.locator(".ProseMirror")).to_have_count(0)
        expect(self.page.locator(CONFIRM)).to_be_hidden()
        self.assertIn(b"Text more", self._blob(file_obj))

    def test_markdown_changes_discarded_on_close_are_not_saved_after(self):
        file_obj, viewer = self._open("draft.md", b"# Draft\n\nText\n", "text/markdown")
        puts = []

        def fail_first_save(route):
            if route.request.method != "PUT":
                route.continue_()
                return
            puts.append(route.request.url)
            if len(puts) == 1:
                route.fulfill(status=500, body="")
            else:
                route.continue_()

        self.page.route("**/content", fail_first_save)
        self._type_in_markdown(viewer, " more")
        self.page.keyboard.press("Escape")
        confirm = self.page.locator(CONFIRM)
        expect(confirm).to_be_visible()
        confirm.get_by_role("button", name="Discard changes").click()

        expect(viewer.locator(".ProseMirror")).to_have_count(0)
        self.page.wait_for_timeout(1000)
        self.assertEqual(len(puts), 1)
        self.assertEqual(self._blob(file_obj), b"# Draft\n\nText\n")

    def test_back_over_unsaved_text_keeps_the_editor_until_answered(self):
        file_obj = tree.create_file(
            self.owner,
            "todo.txt",
            content=ContentFile(b"buy milk\n", name="todo.txt"),
            mime_type="text/plain",
        )
        self.page.goto(f"{self.live_server_url}/files")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self.page.locator(
            f'#listing-items [data-uuid="{file_obj.uuid}"] span[title="todo.txt"]'
        ).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("todo.txt")
        self._type_in_text_editor(viewer, "eggs ")

        self.page.go_back()
        confirm = self.page.locator(CONFIRM)
        expect(confirm).to_be_visible()
        # Still on screen while the question is open.
        expect(viewer.locator(".monaco-editor").first).to_be_visible()
        confirm.get_by_role("button", name="Keep editing").click()

        expect(confirm).to_be_hidden()
        expect(viewer.locator(".monaco-editor").first).to_be_visible()
        self.assertIn(f"open={file_obj.uuid}", self.page.url)
        with self.page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/content")
        ):
            viewer.locator(".monaco-editor textarea").first.focus()
            self.page.keyboard.press("Control+s")
        self.assertEqual(self._blob(file_obj), b"eggs buy milk\n")

    def test_no_markdown_retry_writes_while_the_close_asks(self):
        """The safety interval keeps retrying a failed save: while the close
        asks whether to discard, it must not write what may be let go."""
        self.page.clock.install()
        file_obj, viewer = self._open("draft.md", b"# Draft\n\nText\n", "text/markdown")
        puts = []

        def fail_first_save(route):
            if route.request.method != "PUT":
                route.continue_()
                return
            puts.append(route.request.url)
            if len(puts) == 1:
                route.fulfill(status=500, body="")
            else:
                route.continue_()

        self.page.route("**/content", fail_first_save)
        self._type_in_markdown(viewer, " more")
        self.page.keyboard.press("Escape")
        confirm = self.page.locator(CONFIRM)
        expect(confirm).to_be_visible()

        self.page.clock.run_for(65_000)
        self.page.wait_for_timeout(500)

        self.assertEqual(len(puts), 1)
        confirm.get_by_role("button", name="Discard changes").click()
        expect(viewer.locator(".ProseMirror")).to_have_count(0)
        self.assertEqual(self._blob(file_obj), b"# Draft\n\nText\n")
