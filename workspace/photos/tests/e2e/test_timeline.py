"""E2E cover for the photo timeline: what only a rendered page can prove.

The view tests pin what the server sends; these check that the sentinel
really pulls the next page into the same grid, that a tile opens the Files
viewer, and that the sidebar swaps the listing in place. Skipped unless E2E=1
is set.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileFavorite
from workspace.files.services import tree
from workspace.photos.tests.images import make_photo
from workspace.users.services.settings import set_setting

TILES = "#timeline-grid [data-uuid]"
VIEWER = "[data-file-viewer-inline]"


class PhotosTimelineTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="photographer")
        self.photos = [
            make_photo(
                self.user, f"day{day}.jpg", datetime(2024, 7, day, 12, tzinfo=UTC)
            )
            for day in (14, 13, 12, 11, 10)
        ]
        self.undated = make_photo(self.user, "scan.png", None)
        self.login_as(self.user)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open(self, path="/photos"):
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_selector(TILES)

    def test_timeline_groups_photos_by_month_and_day(self):
        self._open()

        expect(self.page.locator("#timeline-grid [data-month]")).to_have_text(
            ["July 2024"]
        )
        expect(self.page.locator("#timeline-grid [data-day] h3")).to_have_count(5)
        expect(self.page.locator("#timeline-grid [data-undated]")).to_be_visible()
        expect(self.page.locator(TILES)).to_have_count(6)

    @patch("workspace.photos.services.timeline.PAGE_SIZE", 2)
    def test_scrolling_appends_the_next_pages_to_the_same_grid(self):
        self.page.set_viewport_size({"width": 1280, "height": 400})
        self._open()
        expect(self.page.locator(TILES)).not_to_have_count(6)

        for _ in range(4):
            self.page.evaluate(
                "document.getElementById('photos-content').scrollTo(0, 1e9)"
            )
            self.page.wait_for_timeout(300)

        expect(self.page.locator(TILES)).to_have_count(6)
        uuids = self.page.eval_on_selector_all(
            TILES, "tiles => tiles.map(t => t.dataset.uuid)"
        )
        self.assertEqual(uuids, [str(f.uuid) for f in [*self.photos, self.undated]])
        # One grid, one month header, one Undated header: nothing repeated.
        expect(self.page.locator("#timeline-grid")).to_have_count(1)
        expect(self.page.locator("#timeline-grid [data-month]")).to_have_count(1)
        expect(self.page.locator("#timeline-grid [data-undated]")).to_have_count(1)
        expect(self.page.locator("#timeline-more [x-data]")).to_have_count(0)

    @patch("workspace.photos.services.timeline.PAGE_SIZE", 2)
    def test_the_tiles_of_an_appended_page_answer_like_the_first_ones(self):
        self.page.set_viewport_size({"width": 1280, "height": 400})
        self._open()
        for _ in range(4):
            self.page.evaluate(
                "document.getElementById('photos-content').scrollTo(0, 1e9)"
            )
            self.page.wait_for_timeout(300)
        expect(self.page.locator(TILES)).to_have_count(6)
        last = self.page.locator(TILES).last

        last.click(button="right")
        menu = self.page.locator("#photos-context-menu")
        expect(menu.get_by_role("link", name="Open in Files")).to_have_attribute(
            "href", f"/files?open={self.undated.uuid}"
        )
        self.page.keyboard.press("Escape")
        expect(menu).to_be_hidden()

        last.click()
        expect(self.page.locator(VIEWER).locator("h3")).to_have_text("scan.png")

    def test_a_tile_opens_the_files_viewer_in_place_of_the_timeline(self):
        self._open()

        self.page.locator(TILES).first.click()

        viewer = self.page.locator(VIEWER)
        expect(viewer).to_be_visible()
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        expect(self.page.locator("#viewer-panel img").first).to_be_visible()
        expect(self.page.locator("dialog.modal[open]")).to_have_count(0)
        self.assertIn(f"open={self.photos[0].uuid}", self.page.url)
        # It covers the content area only: the sidebar stays beside it.
        content = self.page.locator("#photos-main").bounding_box()
        self.assertEqual(viewer.bounding_box(), content)
        expect(self.page.locator("#photos-nav")).to_be_visible()
        self.assertTrue(
            self.page.evaluate("document.getElementById('photos-main').inert")
        )

        self.page.keyboard.press("ArrowRight")
        expect(viewer.locator("h3")).to_have_text("day13.jpg")
        expect(viewer.locator("text=2 / 6")).to_be_visible()

    @patch("workspace.photos.services.timeline.PAGE_SIZE", 2)
    def test_closing_the_viewer_lands_on_the_last_photo_shown(self):
        self.page.set_viewport_size({"width": 1280, "height": 400})
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")

        # Stepping past the loaded page scrolls the hidden timeline along,
        # so the next page loads behind the viewer.
        for photo in self.photos[1:4]:
            expect(
                self.page.locator(f'{TILES}[data-uuid="{photo.uuid}"]')
            ).to_have_count(1)
            self.page.keyboard.press("ArrowRight")
            expect(viewer.locator("h3")).to_have_text(photo.name)

        viewer.get_by_role("button", name="Close").click()

        expect(viewer).to_be_hidden()
        self.assertNotIn("open=", self.page.url)
        self.assertFalse(
            self.page.evaluate("document.getElementById('photos-main').inert")
        )
        last = self.page.locator(f'{TILES}[data-uuid="{self.photos[3].uuid}"]')
        expect(last).to_be_in_viewport()
        self.assertTrue(last.evaluate("tile => tile.contains(document.activeElement)"))

    def test_browser_back_closes_the_viewer_and_forward_reopens_it(self):
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")

        self.page.go_back()
        expect(viewer).to_be_hidden()
        expect(self.page).to_have_url(f"{self.live_server_url}/photos")

        self.page.go_forward()
        expect(viewer.locator("h3")).to_have_text("day14.jpg")

    def test_select_all_stays_off_the_tiles_behind_the_viewer(self):
        self._open()
        self.page.locator(TILES).first.click()
        expect(self.page.locator(f"{VIEWER} h3")).to_have_text("day14.jpg")

        self.page.keyboard.press("Control+a")
        self.page.wait_for_timeout(200)

        expect(self.page.locator("[data-selecting]")).to_have_count(0)

    def test_the_properties_button_opens_the_panel_and_follows_the_gallery(self):
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        panel = self.page.locator("#properties-sidebar")

        viewer.get_by_role("button", name="Properties").click()
        expect(panel.locator("#properties-content h3")).to_have_text("day14.jpg")

        self.page.keyboard.press("ArrowRight")
        expect(viewer.locator("h3")).to_have_text("day13.jpg")
        expect(panel.locator("#properties-content h3")).to_have_text("day13.jpg")

        viewer.get_by_role("button", name="Properties").click()
        expect(panel).to_be_hidden()

    def test_the_header_star_marks_the_photo_and_its_tile(self):
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        star = viewer.locator("[data-viewer-favorite]")

        star.click()

        expect(star).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator(TILES).first).to_have_attribute("data-favorite", "1")
        self.assertTrue(
            FileFavorite.objects.filter(owner=self.user, file=self.photos[0]).exists()
        )

    def test_a_sidebar_link_takes_the_viewer_away(self):
        FileFavorite.objects.create(owner=self.user, file=self.photos[1])
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")

        self.page.locator("#photos-nav a[href='/photos?favorites=1']").click()

        expect(self.page).to_have_url(f"{self.live_server_url}/photos?favorites=1")
        expect(viewer).to_be_hidden()
        expect(self.page.locator(TILES)).to_have_count(1)
        self.assertFalse(
            self.page.evaluate("document.getElementById('photos-main').inert")
        )
        # Back returns to the photo, over the listing it was opened from.
        self.page.go_back()
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        expect(self.page.locator(TILES)).to_have_count(6)

    def test_opening_a_search_hit_lands_on_the_photo(self):
        target = self.photos[2]

        self.page.goto(
            f"{self.live_server_url}/photos?date=2024-07-12&open={target.uuid}"
        )

        expect(self.page.locator(f"{VIEWER} h3")).to_have_text("day12.jpg")
        # The newer days load above it, so the photo keeps its place in order.
        expect(self.page.locator(TILES)).to_have_count(6)
        uuids = self.page.eval_on_selector_all(
            TILES, "tiles => tiles.map(t => t.dataset.uuid)"
        )
        self.assertEqual(uuids, [str(f.uuid) for f in [*self.photos, self.undated]])

    @patch("workspace.photos.services.timeline.PAGE_SIZE", 1)
    def test_a_date_jump_scrolls_up_to_the_newer_photos(self):
        older = make_photo(self.user, "june.jpg", datetime(2024, 6, 2, 12, tzinfo=UTC))
        self.page.set_viewport_size({"width": 1280, "height": 400})
        self._open("/photos?date=2024-06")
        target = self.page.locator(f"{TILES}[data-uuid='{older.uuid}']")
        expect(target).to_be_visible()

        # The newer days are put above it as the top comes into reach, and
        # the photo jumped to stays where it was on screen.
        expect(self.page.locator(TILES)).to_have_count(7)
        expect(target).to_be_in_viewport()
        self.assertGreater(
            self.page.evaluate("document.getElementById('photos-content').scrollTop"),
            0,
        )
        for _ in range(4):
            self.page.evaluate(
                "document.getElementById('photos-content').scrollTo(0, 0)"
            )
            self.page.wait_for_timeout(300)

        uuids = self.page.eval_on_selector_all(
            TILES, "tiles => tiles.map(t => t.dataset.uuid)"
        )
        self.assertEqual(
            uuids, [str(f.uuid) for f in [*self.photos, older, self.undated]]
        )
        # One header per month, July's only on top of July, each day titled once.
        expect(self.page.locator("#timeline-grid [data-month]")).to_have_text(
            ["July 2024", "June 2024"]
        )
        expect(self.page.locator("#timeline-grid [data-day] h3")).to_have_count(6)
        expect(self.page.locator("#timeline-less [x-data]")).to_have_count(0)

    def test_sidebar_swaps_the_listing_in_place(self):
        FileFavorite.objects.create(owner=self.user, file=self.photos[1])
        self._open()

        self.page.locator("#photos-nav a[href='/photos?favorites=1']").click()

        expect(self.page).to_have_url(f"{self.live_server_url}/photos?favorites=1")
        expect(self.page.locator(TILES)).to_have_count(1)
        expect(self.page.locator("#photos-content h1")).to_have_text("Favorites")

    def test_collapsed_sidebar_is_the_rail_from_the_first_paint(self):
        set_setting(self.user, "photos", "sidebar_collapsed", True)
        self.context.add_init_script(
            """
            window.__firstAsideClass = null;
            new MutationObserver(() => {
              const aside = document.querySelector('.drawer-side aside');
              if (aside && window.__firstAsideClass === null) {
                window.__firstAsideClass = aside.className;
              }
            }).observe(document, { childList: true, subtree: true });
            """
        )

        self._open()

        first = self.page.evaluate("window.__firstAsideClass").split()
        self.assertIn("w-16", first)
        self.assertNotIn("w-72", first)
        box = self.page.locator(".drawer-side aside").bounding_box()
        self.assertEqual(round(box["width"]), 64)

    def _tile_width(self):
        return round(self.page.locator(TILES).first.bounding_box()["width"])

    def test_the_size_slider_resizes_the_tiles_and_remembers_the_size(self):
        set_setting(self.user, "photos", "tile_size", 1)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self._open()
        self.assertEqual(self._tile_width(), 96)

        self.page.get_by_title("Tile size").fill("5")

        self.page.wait_for_function(
            "(sel) => document.querySelector(sel).offsetWidth === 256", arg=TILES
        )
        self.page.wait_for_function(
            "() => fetch('/api/v1/settings/photos/tile_size')"
            ".then(r => r.json()).then(d => (window.__saved = d.value))"
            " && window.__saved === 5"
        )
        # A sidebar navigation swaps the grid, not the size.
        self.page.locator("#photos-nav a[href='/photos?favorites=1']").click()
        expect(self.page).to_have_url(f"{self.live_server_url}/photos?favorites=1")
        self.page.locator("#photos-nav a[href='/photos']").first.click()
        expect(self.page.locator(TILES)).to_have_count(6)
        self.assertEqual(self._tile_width(), 256)
        expect(self.page.get_by_title("Tile size")).to_have_value("5")

    def test_the_size_slider_tells_the_thumbnails_their_new_width(self):
        set_setting(self.user, "photos", "tile_size", 1)
        File.objects.filter(pk=self.photos[0].pk).update(has_thumbnail=True)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self._open()
        image = self.page.locator(TILES).first.locator("img")
        expect(image).to_have_attribute(
            "sizes", re.compile(r"\(min-width: 640px\) 96px")
        )

        self.page.get_by_title("Tile size").fill("5")

        expect(image).to_have_attribute(
            "sizes", re.compile(r"\(min-width: 640px\) 256px")
        )

    def test_scope_tabs_switch_the_library_in_place(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        bob = self.create_user(username="bob")
        root = tree.create_folder(owner=bob, name="Family", group=family)
        shared = make_photo(
            bob, "family.jpg", datetime(2024, 7, 9, 12, tzinfo=UTC), parent=root
        )
        self._open()
        tabs = self.page.locator("nav[aria-label='Library'] a")
        expect(tabs).to_have_text(["Mine", "All", "Family"])

        tabs.nth(2).click()

        expect(self.page).to_have_url(
            f"{self.live_server_url}/photos?scope=group%3A{family.pk}"
        )
        expect(self.page.locator(TILES)).to_have_count(1)
        expect(self.page.locator(TILES).first).to_have_attribute(
            "data-uuid", str(shared.uuid)
        )
        expect(tabs.nth(2)).to_have_attribute("aria-current", "page")

        self.page.locator("nav[aria-label='Library'] a", has_text="All").click()

        expect(self.page.locator(TILES)).to_have_count(7)

    def test_coming_back_to_a_swapped_view_loads_the_whole_page(self):
        # A swap is answered with the two targets alone, on the url it pushes:
        # returning there from another page must not show that fragment bare.
        FileFavorite.objects.create(owner=self.user, file=self.photos[1])
        self._open()
        self.page.locator("#photos-nav a[href='/photos?favorites=1']").click()
        expect(self.page.locator(TILES)).to_have_count(1)

        self.page.goto(f"{self.live_server_url}/files")
        self.page.go_back()

        expect(self.page).to_have_url(f"{self.live_server_url}/photos?favorites=1")
        expect(self.page.locator(".drawer-side aside")).to_be_visible()
        expect(self.page.locator("#photos-content h1")).to_have_text("Favorites")
        expect(self.page.locator(TILES)).to_have_count(1)
        expect(self.page.locator("#properties-sidebar")).to_have_count(1)

    def _open_menu(self, index=0):
        tile = self.page.locator(TILES).nth(index)
        tile.hover()
        tile.get_by_role("button", name="More actions").click()
        menu = self.page.locator("#photos-context-menu")
        expect(menu).to_be_visible()
        expect(menu.get_by_role("button", name="Properties")).to_be_visible()
        return menu

    def test_more_actions_opens_the_files_properties_panel(self):
        self._open()

        self._open_menu().get_by_role("button", name="Properties").click()

        panel = self.page.locator("#properties-sidebar")
        expect(panel).to_be_visible()
        expect(panel.locator("#properties-content")).to_contain_text("day14.jpg")
        expect(self.page.locator("#photos-context-menu")).to_be_hidden()

        panel.get_by_role("button").first.click()
        expect(panel).to_be_hidden()

    def test_browser_back_closes_the_properties_panel_on_a_phone(self):
        self.page.set_viewport_size({"width": 375, "height": 800})
        self._open()
        panel = self.page.locator("#properties-sidebar")

        self._open_menu().get_by_role("button", name="Properties").click()
        expect(panel.locator("#properties-content h3")).to_have_text("day14.jpg")
        self.assertIn(f"properties={self.photos[0].uuid}", self.page.url)

        self.page.go_back()
        expect(panel).to_be_hidden()
        expect(self.page).to_have_url(f"{self.live_server_url}/photos")

        self.page.go_forward()
        expect(panel.locator("#properties-content h3")).to_have_text("day14.jpg")

    def test_browser_back_closes_the_panel_over_the_viewer_and_keeps_the_viewer(self):
        self._open()
        self.page.locator(TILES).first.click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        panel = self.page.locator("#properties-sidebar")
        viewer.get_by_role("button", name="Properties").click()
        expect(panel.locator("#properties-content h3")).to_have_text("day14.jpg")

        self.page.go_back()

        expect(panel).to_be_hidden()
        expect(viewer.locator("h3")).to_have_text("day14.jpg")
        self.assertNotIn("properties=", self.page.url)

        self.page.go_back()
        expect(viewer).to_be_hidden()

    def test_closing_the_panel_steps_back_over_its_entry(self):
        self._open()
        panel = self.page.locator("#properties-sidebar")
        self._open_menu().get_by_role("button", name="Properties").click()
        expect(panel).to_be_visible()

        panel.get_by_role("button").first.click()

        expect(panel).to_be_hidden()
        expect(self.page).to_have_url(f"{self.live_server_url}/photos")
        self.page.go_forward()
        expect(panel.locator("#properties-content h3")).to_have_text("day14.jpg")

    def test_renaming_from_the_menu_renames_the_tile_and_nothing_else(self):
        File.objects.filter(pk=self.photos[0].pk).update(has_thumbnail=True)
        self._open()
        tile = self.page.locator(TILES).first

        self._open_menu().get_by_role("button", name="Rename").click()
        dialog = self.page.locator("#rename-dialog")
        dialog.locator("input").fill("sunset.jpg")
        dialog.get_by_role("button", name="Rename").click()

        expect(tile).to_have_attribute("data-display-name", "sunset.jpg")
        expect(tile.locator("button").first).to_have_attribute("title", "sunset.jpg")
        expect(tile.locator("img")).to_have_attribute("alt", "sunset.jpg")
        expect(tile.locator("[aria-haspopup='menu']")).to_have_attribute(
            "aria-label", "More actions for sunset.jpg"
        )
        for label in ("Add to favorites", "Remove from favorites"):
            expect(tile.locator(f"[aria-label='{label}']")).to_have_attribute(
                "title", label
            )

    def test_right_click_opens_the_same_menu(self):
        self._open()

        self.page.locator(TILES).first.click(button="right")

        menu = self.page.locator("#photos-context-menu")
        expect(menu).to_be_visible()
        expect(menu.get_by_role("link", name="Open in Files")).to_have_attribute(
            "href", f"/files?open={self.photos[0].uuid}"
        )

    def test_favoriting_from_the_menu_stars_the_tile(self):
        self._open()
        tile = self.page.locator(TILES).first
        expect(tile).to_have_attribute("data-favorite", "0")

        self._open_menu().get_by_role("button", name="Add to favorites").click()

        expect(tile).to_have_attribute("data-favorite", "1")
        self.assertTrue(
            FileFavorite.objects.filter(owner=self.user, file=self.photos[0]).exists()
        )

    def test_the_tile_star_toggles_the_favorite(self):
        self._open()
        tile = self.page.locator(TILES).first
        tile.hover()

        tile.get_by_role("button", name="Add to favorites").click()

        expect(tile).to_have_attribute("data-favorite", "1")
        expect(tile.get_by_role("button", name="Remove from favorites")).to_be_visible()
        self.assertTrue(
            FileFavorite.objects.filter(owner=self.user, file=self.photos[0]).exists()
        )

        tile.get_by_role("button", name="Remove from favorites").click()

        expect(tile).to_have_attribute("data-favorite", "0")
        self.assertFalse(
            FileFavorite.objects.filter(owner=self.user, file=self.photos[0]).exists()
        )
