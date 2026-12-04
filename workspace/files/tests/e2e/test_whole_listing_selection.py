"""E2E: selecting everything in a large folder selects the listing itself.

The box in the header selects the listing by its query while rows are left to
load: no page is read for it, the bar counts what the footer counts, and a
bulk action reaches the rows the page never held.
"""

from __future__ import annotations

from unittest.mock import patch

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileFavorite
from workspace.files.services import tree

ROWS = "#folder-browser tbody tr[data-uuid]"
SELECTED = f"{ROWS}[data-selected]"
MORE = "#folder-browser #listing-more[data-url]"
SCROLLER = "#folder-browser [data-listing-scroll]"
SELECT_ALL = "#folder-browser thead input[type=checkbox]"
COUNT = 100
PAGE = 40


@patch("workspace.files.ui.views.PAGE_SIZE", PAGE)
class WholeListingSelectionTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.folder = tree.create_folder(self.owner, "Archive")
        self.names = [f"file-{index:03}.txt" for index in range(COUNT)]
        for name in self.names:
            File.objects.create(
                owner=self.owner,
                name=name,
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
                parent=self.folder,
            )
        self.login_as(self.owner)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open(self, query=""):
        self.page.set_viewport_size({"width": 1280, "height": 700})
        self.page.goto(f"{self.live_server_url}/files/{self.folder.pk}{query}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        expect(self.page.locator(ROWS).first).to_be_visible()
        self.page.evaluate(
            """() => {
              window._filePrefsCache = window._filePrefsCache || {};
              window._filePrefsCache.confirmBeforeDelete = false;
            }"""
        )

    def _bar(self):
        return self.page.locator("#folder-browser").get_by_text("items selected")

    def _action(self, label):
        return self.page.locator(f'#folder-browser button[title="{label}"]')

    def _live(self):
        return File.objects.filter(parent=self.folder, deleted_at__isnull=True)

    def test_the_box_selects_the_listing_and_loads_no_page(self):
        self._open()

        self.page.locator(SELECT_ALL).click()

        expect(self._bar()).to_have_text("All 100 items selected")
        expect(self.page.locator(SELECTED)).to_have_count(PAGE)
        expect(self.page.locator(ROWS)).to_have_count(PAGE)
        expect(self.page.locator(MORE)).to_have_count(1)
        expect(self.page.locator(SELECT_ALL)).to_be_checked()
        expect(self.page.locator("#listing-footer")).to_contain_text("100 selected")

    def test_a_bulk_action_reaches_the_rows_never_loaded(self):
        self._open()
        self.page.locator(SELECT_ALL).click()

        self._action("Delete").click()

        expect(self.page.locator(ROWS)).to_have_count(0)
        self.assertEqual(self._live().count(), 0)

    def test_an_unticked_row_is_left_out(self):
        self._open()
        kept = File.objects.get(parent=self.folder, name="file-003.txt")
        self.page.locator(SELECT_ALL).click()

        self.page.locator(f'tr[data-uuid="{kept.pk}"] input[data-select-item]').click()
        expect(self._bar()).to_have_text("99 items selected")
        self._action("Add to favorites").click()

        expect(self._bar()).to_be_hidden()
        starred = FileFavorite.objects.filter(owner=self.owner)
        self.assertEqual(starred.count(), COUNT - 1)
        self.assertFalse(starred.filter(file=kept).exists())

    def test_the_filters_narrow_what_is_selected(self):
        self._open("?q=file-0")

        self.page.locator(SELECT_ALL).click()
        expect(self._bar()).to_have_text("All 100 items selected")
        self.page.locator(SELECT_ALL).click()
        self.page.locator("#folder-browser").get_by_placeholder("Filter by name").fill(
            "file-09"
        )
        expect(self.page.locator(ROWS)).to_have_count(10)

        # Every row of this listing is loaded: its rows are selected.
        self.page.locator(SELECT_ALL).click()
        expect(self._bar()).to_have_text("10 items selected")
        self._action("Delete").click()

        expect(self.page.locator(ROWS)).to_have_count(0)
        self.assertEqual(self._live().count(), COUNT - 10)

    def test_changing_the_filter_ends_the_selection(self):
        self._open()
        self.page.locator(SELECT_ALL).click()
        expect(self._bar()).to_have_text("All 100 items selected")

        self.page.locator(SELECT_ALL).click()
        expect(self._bar()).to_be_hidden()
        self.page.locator(SELECT_ALL).click()
        self.page.evaluate(
            """() => {
              const table = Alpine.$data(document.querySelector('#folder-browser [x-data^="fileTableWithView"]'));
              table.typeFilter = 'folders';
            }"""
        )

        expect(self._bar()).to_be_hidden()
        self.assertEqual(self._live().count(), COUNT)

    def test_a_page_that_arrives_is_selected_too(self):
        self._open()
        self.page.locator(SELECT_ALL).click()

        self.page.locator(SCROLLER).evaluate(
            "el => { el.scrollTop = el.scrollHeight; }"
        )

        expect(self.page.locator(ROWS)).to_have_count(2 * PAGE)
        expect(self.page.locator(SELECTED)).to_have_count(2 * PAGE)
        expect(self._bar()).to_have_text("All 100 items selected")

    def test_a_re_render_keeps_the_listing_selected_and_its_actions(self):
        self._open()
        self.page.locator(SELECT_ALL).click()
        expect(self._action("Delete")).to_be_enabled()
        self.page.evaluate(
            "document.querySelector('#folder-browser').renderedBefore = true"
        )

        self.page.evaluate("window.dispatchEvent(new CustomEvent('sse:reconnect'))")
        self.page.wait_for_function(
            "() => document.querySelector('#folder-browser').renderedBefore !== true"
        )

        expect(self._bar()).to_have_text("All 100 items selected")
        expect(self.page.locator(SELECTED)).to_have_count(PAGE)
        expect(self._action("Delete")).to_be_enabled()
