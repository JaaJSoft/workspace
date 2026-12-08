"""E2E: the right-click menu of a face tile on a person's Faces tab acts on
the selection and keeps the keyboard with it. Skipped unless E2E=1."""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.photos.models import FaceCluster
from workspace.photos.services.face_grouping import cluster_owner
from workspace.photos.tests.faces import FacesTestMixin, faces_on, opt_in
from workspace.photos.tests.images import ALICE
from workspace.photos.tests.test_face_api import library_photo


@faces_on
class FaceMenuTests(FacesTestMixin, PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        user = self.create_user(username="facer")
        opt_in(user)
        for name, x in (("a-1.png", 40), ("a-2.png", 200), ("a-3.png", 90)):
            library_photo(user, name, (ALICE, (x, 50, 100)))
        cluster_owner(user.pk)
        cluster = FaceCluster.objects.get(owner=user)
        self.login_as(user)
        self.page.goto(
            f"{self.live_server_url}/photos/people/faces?cluster={cluster.pk}"
        )
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        self.tiles = self.page.locator("[data-face-uuid]")
        self.menu = self.page.locator("#photos-face-menu")
        expect(self.tiles).to_have_count(3)

    def test_one_face_gets_its_own_rows_and_the_focus(self):
        self.tiles.nth(1).click(button="right")

        expect(self.menu).to_be_visible()
        expect(self.menu.get_by_text("Open the photo")).to_be_visible()
        expect(self.menu.get_by_text("Set as cover")).to_be_visible()
        expect(self.menu.get_by_text("Hide", exact=True)).to_be_visible()
        expect(self.tiles.nth(1).locator("button").first).to_have_attribute(
            "aria-pressed", "true"
        )
        focused_in_menu = "document.getElementById('photos-face-menu').contains(document.activeElement)"
        self.page.wait_for_function(focused_in_menu)

        self.page.keyboard.press("Escape")

        expect(self.menu).to_be_hidden()
        expect(self.tiles.nth(1).locator("button").first).to_be_focused()
        expect(self.tiles.nth(1).locator("button").first).to_have_attribute(
            "aria-pressed", "true"
        )

    def test_a_face_of_a_selection_speaks_for_all_of_it(self):
        self.tiles.nth(0).locator("button").first.click()
        self.tiles.nth(2).locator("button").first.click()

        self.tiles.nth(2).click(button="right")

        expect(self.menu).to_be_visible()
        expect(self.menu.locator(".menu-title")).to_have_text("2 faces")
        expect(self.menu.get_by_text("Open the photo")).to_be_hidden()
        expect(self.menu.get_by_text("Hide", exact=True)).to_be_visible()
