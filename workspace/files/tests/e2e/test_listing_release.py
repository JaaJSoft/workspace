"""E2E: moving between folders lets the previous listings go.

Every move swaps #folder-browser for a new one. Anything that still reaches a
listing once it left the page - alpine-ajax's own bookkeeping, a listener a
component inside it put on window - keeps all of its rows alive, so a long
session in Files grows by a listing per click.

Skipped unless E2E=1.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.common.tests.e2e.garbage import released, watch
from workspace.files.models import File


class ListingReleaseTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.folders = [
            File.objects.create(
                owner=self.user, name=name, node_type=File.NodeType.FOLDER
            )
            for name in ("Reports", "Archive")
        ]
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/files")
        self.title = self.page.locator("#folder-browser h1")
        self.root_title = self.title.inner_text()

    def _open(self, folder):
        self.page.locator(f'a[data-folder-link][href$="{folder.uuid}"]').click()
        expect(self.title).to_have_text(folder.name)

    def test_a_listing_navigated_away_from_is_released(self):
        watch(self.page, "#folder-browser", "root")

        self._open(self.folders[0])
        self.page.go_back()
        expect(self.title).to_have_text(self.root_title)
        self._open(self.folders[1])

        self.assertTrue(
            released(self.page, "root"), "the first listing is still reachable"
        )
