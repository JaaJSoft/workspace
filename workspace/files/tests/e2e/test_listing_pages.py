"""E2E: a large folder is read a page at a time.

The server renders the first page of the listing and a sentinel at its end;
scrolling it into view appends the next page in place. The toolbar's search
is the address's ``q``, filtered by the server. Selecting everything reads
the pages left first, and a re-render asks again for every page the listing
had loaded, so the rows the user scrolled to are still there.
"""

from __future__ import annotations

from unittest.mock import patch

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File

ROWS = "#folder-browser tbody tr[data-uuid]"
MORE = "#folder-browser #listing-more[data-url]"
SCROLLER = "#folder-browser [data-listing-scroll]"
COUNT = 100


@patch("workspace.files.ui.views.PAGE_SIZE", 40)
class ListingPagesTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.names = [f"file-{index:03}.txt" for index in range(COUNT)]
        for name in self.names:
            File.objects.create(
                owner=self.owner,
                name=name,
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
            )
        self.login_as(self.owner)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open(self, path="/files"):
        self.page.set_viewport_size({"width": 1280, "height": 700})
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        expect(self.page.locator(ROWS).first).to_be_visible()

    def _loaded(self):
        return self.page.locator(ROWS).count()

    def _scroll_to_the_end(self):
        self.page.locator(SCROLLER).evaluate(
            "el => { el.scrollTop = el.scrollHeight; }"
        )

    def _names(self):
        return self.page.locator(ROWS).evaluate_all(
            "rows => rows.map(r => r.dataset.displayName)"
        )

    def test_scrolling_appends_the_pages_in_order_until_none_is_left(self):
        self._open()
        expect(self.page.locator(MORE)).to_have_count(1)
        self.assertLess(self._loaded(), COUNT)

        while self.page.locator(MORE).count():
            loaded = self._loaded()
            self._scroll_to_the_end()
            self.page.wait_for_function(
                f"() => document.querySelectorAll({ROWS!r}).length > {loaded}"
            )

        self.assertEqual(self._names(), self.names)
        expect(self.page.locator("#listing-footer")).to_contain_text("100 items")

    def test_the_search_is_the_address_and_the_server_filters(self):
        self._open()

        self.page.locator("#folder-browser").get_by_placeholder("Filter by name").fill(
            "FILE-09"
        )

        expect(self.page.locator(ROWS)).to_have_count(10)
        self.assertEqual(self._names(), self.names[90:])
        self.assertIn("q=FILE-09", self.page.url)
        expect(self.page.locator("#listing-footer")).to_contain_text("10 of 100 items")

    def test_selecting_all_reads_every_page_first(self):
        self._open()
        self.assertLess(self._loaded(), COUNT)

        self.page.locator("#folder-browser thead input[type=checkbox]").click()

        expect(self.page.locator(ROWS)).to_have_count(COUNT)
        expect(self.page.locator(f"{ROWS}[data-selected]")).to_have_count(COUNT)
        expect(self.page.locator(MORE)).to_have_count(0)

    def test_a_re_render_keeps_the_rows_and_the_scroll(self):
        self._open()
        loaded = self._loaded()
        self._scroll_to_the_end()
        self.page.wait_for_function(
            f"() => document.querySelectorAll({ROWS!r}).length > {loaded}"
        )
        loaded = self._loaded()
        scrolled = self.page.locator(SCROLLER).evaluate("el => el.scrollTop")
        self.page.evaluate(
            "document.querySelector('#folder-browser').renderedBefore = true"
        )

        self.page.evaluate("window.dispatchEvent(new CustomEvent('sse:reconnect'))")
        self.page.wait_for_function(
            "() => document.querySelector('#folder-browser').renderedBefore !== true"
        )

        expect(self.page.locator(ROWS)).to_have_count(loaded)
        self.assertEqual(
            self.page.locator(SCROLLER).evaluate("el => el.scrollTop"), scrolled
        )

    def test_a_re_render_once_every_page_is_in_keeps_every_row(self):
        self._open()
        while self.page.locator(MORE).count():
            loaded = self._loaded()
            self._scroll_to_the_end()
            self.page.wait_for_function(
                f"() => document.querySelectorAll({ROWS!r}).length > {loaded}"
            )
        self.page.evaluate(
            "document.querySelector('#folder-browser').renderedBefore = true"
        )

        self.page.evaluate("window.dispatchEvent(new CustomEvent('sse:reconnect'))")
        self.page.wait_for_function(
            "() => document.querySelector('#folder-browser').renderedBefore !== true"
        )

        expect(self.page.locator(ROWS)).to_have_count(COUNT)

    def test_a_link_to_a_file_far_down_opens_on_the_rows_up_to_it(self):
        target = File.objects.get(name="file-090.txt")

        self._open(f"/files?open={target.uuid}")

        self.assertGreaterEqual(self._loaded(), 91)
        expect(self.page.locator(f"{ROWS}[data-uuid='{target.uuid}']")).to_be_attached()
