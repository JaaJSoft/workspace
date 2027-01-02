"""E2E: a text file closed in the Monaco viewer lets the viewer go.

Ctrl+S used to be bound with ``editor.addCommand``, which registers in
Monaco's global command registry: disposing the editor left the handler
there, and with it the closed viewer and all its nodes, one more per file
opened. The editing lock did the same when its answer landed after the
viewer closed: the heartbeat it started held the viewer and renewed the lock.

Skipped unless E2E=1.
"""

from __future__ import annotations

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.common.tests.e2e.garbage import released, watch
from workspace.files.services import tree

VIEWER = "[data-file-viewer-inline]"


class TextViewerReleaseTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="text-viewer")
        self.folder = tree.create_folder(self.user, "Scripts")
        self.files = [
            tree.create_file(
                owner=self.user,
                name=name,
                parent=self.folder,
                content=SimpleUploadedFile(name, body, content_type="text/plain"),
                acting_user=self.user,
            )
            for name, body in (("alpha.txt", b"alpha\n"), ("bravo.txt", b"bravo\n"))
        ]
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/files/{self.folder.uuid}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open(self, file_obj):
        self.page.locator(
            f'#listing-items [data-uuid="{file_obj.uuid}"] span[title="{file_obj.name}"]'
        ).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text(file_obj.name)
        expect(viewer.locator(".monaco-editor").first).to_be_visible(timeout=20000)
        return viewer

    def _close(self):
        self.page.keyboard.press("Escape")
        expect(self.page.locator(VIEWER).locator("h3")).to_be_hidden()

    def test_a_closed_viewer_is_released(self):
        self._open(self.files[0])
        watch(self.page, '[x-data^="textViewerMonaco"]', "first")
        self._close()

        self._open(self.files[1])
        self._close()

        self.assertTrue(
            released(self.page, "first"), "the closed viewer is still reachable"
        )

    def test_a_viewer_closed_before_its_lock_arrives_is_released(self):
        held = []
        self.page.route(
            "**/lock",
            lambda route: (
                held.append(route)
                if route.request.method == "PUT"
                else route.continue_()
            ),
        )
        with self.page.expect_request(
            lambda r: r.method == "PUT" and r.url.endswith("/lock")
        ):
            self._open(self.files[0])
        watch(self.page, '[x-data^="textViewerMonaco"]', "first")
        self._close()

        with self.page.expect_response(
            lambda r: r.request.method == "DELETE" and r.url.endswith("/lock")
        ):
            for route in held:
                route.continue_()

        self.assertTrue(
            released(self.page, "first"), "the closed viewer is still reachable"
        )
        self.files[0].refresh_from_db()
        self.assertIsNone(self.files[0].locked_by_id)

    def test_a_viewer_closed_while_monaco_loads_starts_no_editor(self):
        held, locks = [], []
        self.page.route("**/monaco/monaco-editor.js", held.append)
        self.page.on(
            "request",
            lambda r: locks.append(r.method) if r.url.endswith("/lock") else None,
        )
        file_obj = self.files[0]
        with self.page.expect_request("**/monaco/monaco-editor.js") as asked:
            self.page.locator(
                f'#listing-items [data-uuid="{file_obj.uuid}"] '
                f'span[title="{file_obj.name}"]'
            ).first.click()
        self._close()

        held[0].continue_()
        # Settles after the viewer's own import of the same module.
        self.page.evaluate("(url) => import(url).then(() => {})", asked.value.url)

        expect(self.page.locator(".monaco-editor")).to_have_count(0)
        self.assertEqual(locks, [])

    def test_ctrl_s_saves_once(self):
        viewer = self._open(self.files[0])
        writes = []
        self.page.on(
            "request",
            lambda request: (
                writes.append(request.url)
                if request.method == "PUT" and request.url.endswith("/content")
                else None
            ),
        )

        viewer.locator(".monaco-editor textarea").first.focus()
        self.page.keyboard.type("edited ")
        with self.page.expect_response(lambda r: r.request.method == "PUT"):
            self.page.keyboard.press("Control+s")
        self.page.wait_for_timeout(1000)

        self.assertEqual(len(writes), 1, writes)
