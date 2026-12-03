"""E2E: an upload shows in the listing as each file lands, not once the queue drains.

The queue announces every file the server stored; the page asks the listing
for those nodes alone and places them, leaving the other items untouched.
One upload is held on its way to the server here, so the queue still has a
file in flight while the others are expected on screen.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File

ITEMS = "#listing-items [data-uuid]"

ADD_UPLOADS = """([names, folderId]) => Alpine.store('uploads').add(
  names.map((name) => ({ file: new File([name], name, { type: 'text/plain' }), folderId }))
)"""


class UploadListingRefreshTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.alpha = File.objects.create(
            owner=self.owner,
            name="alpha.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        self.folder = File.objects.create(
            owner=self.owner, name="Inbox", node_type=File.NodeType.FOLDER
        )
        self.login_as(self.owner)
        self.held = []
        self.page.route("**/api/v1/files", self._hold_slow_upload)

    def _hold_slow_upload(self, route):
        body = route.request.post_data_buffer or b""
        if route.request.method == "POST" and b"slow.txt" in body:
            self.held.append(route)
            return
        route.continue_()

    def _open(self, items):
        with self.page.expect_response(
            lambda r: (
                r.request.method == "POST"
                and "/api/v1/files/available-actions" in r.url
            )
        ):
            self.page.goto(f"{self.live_server_url}/files")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        expect(self.page.locator(ITEMS)).to_have_count(items)
        # A mark on every element: a re-rendered item is a new one without it.
        self.page.locator(ITEMS).evaluate_all(
            "(items) => items.forEach((item) => { item.keptSinceLoad = true; })"
        )

    def _row(self, name):
        return self.page.locator(ITEMS).filter(has_text=name)

    def _pending(self):
        return self.page.evaluate("Alpine.store('uploads').pendingCount")

    def test_a_file_shows_while_the_rest_of_the_queue_goes_up(self):
        self._open(items=2)

        self.page.evaluate(ADD_UPLOADS, [["fast.txt", "slow.txt"], None])

        expect(self._row("fast.txt")).to_have_count(1)
        self.assertEqual(len(self.held), 1)
        self.assertEqual(self._pending(), 1)
        expect(self._row("slow.txt")).to_have_count(0)
        self.assertTrue(
            self._row("alpha.txt").evaluate("(item) => item.keptSinceLoad === true"),
            "the items already listed are left alone",
        )

        self.held.pop().continue_()

        expect(self._row("slow.txt")).to_have_count(1)
        expect(self.page.locator(ITEMS)).to_have_count(4)

    def test_a_file_landing_in_a_folder_opened_meanwhile_shows_there(self):
        self._open(items=2)

        self.page.evaluate(
            ADD_UPLOADS, [["first.txt", "slow.txt"], str(self.folder.uuid)]
        )
        self.page.wait_for_function("Alpine.store('uploads').pendingCount === 1")
        self.assertEqual(len(self.held), 1)
        expect(self._row("first.txt")).to_have_count(0)

        self.page.evaluate(
            "(uuid) => window.folderNav.navigateTo('/files/' + uuid)",
            str(self.folder.uuid),
        )
        expect(self.page.locator("#folder-browser")).to_have_attribute(
            "data-folder", str(self.folder.uuid)
        )
        expect(self._row("first.txt")).to_have_count(1)

        self.held.pop().continue_()

        expect(self._row("slow.txt")).to_have_count(1)
        self.assertEqual(self._pending(), 0)
