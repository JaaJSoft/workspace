"""E2E: starring a file places its own item again, not the whole listing.

A favorite gained or lost changes one item of a listing. The page asks the
listing for that node alone and the server says where it goes now: the other
items are the same elements as before, the starred one moves under the
Favorite sort and leaves under the Favorites filter or in the Favorites
listing. A render of the listing already on its way when the star lands was
read before it: the item is asked for once more when that render lands.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import File, FileFavorite
from workspace.users.services.settings import set_setting

# The listing's own items: one the server just sent waits in #listing-incoming
# until it is placed, and would be found twice from #folder-browser.
ITEMS = "#listing-items [data-uuid]"
TABLE = "Alpine.$data(document.querySelector('[x-data^=fileTableWithView]'))"


class FavoriteInPlaceTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.create_user(username="owner")
        self.alpha, self.beta, self.gamma = (
            File.objects.create(
                owner=self.owner,
                name=name,
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
            )
            for name in ("alpha.txt", "beta.txt", "gamma.txt")
        )
        FileFavorite.objects.create(owner=self.owner, file=self.gamma)
        self.login_as(self.owner)
        self.listing_requests = []
        self.page.on("request", self._record)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _record(self, request):
        # The listing's own requests: the sidebar refreshes its pins apart.
        if (
            request.headers.get("x-alpine-request")
            and urlsplit(request.url).path == "/files"
        ):
            self.listing_requests.append(request.url)

    def _open(self, mode="list", query="", items=3):
        set_setting(self.owner, "files", "preferences", {"defaultViewMode": mode})
        with self.page.expect_response(
            lambda r: (
                r.request.method == "POST"
                and "/api/v1/files/available-actions" in r.url
            )
        ):
            self.page.goto(f"{self.live_server_url}/files{query}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")
        expect(self.page.locator(ITEMS)).to_have_count(items)
        # A mark on every element: a re-rendered item is a new one without it.
        self._mark_kept()

    def _item(self, node):
        return self.page.locator(f"#listing-items [data-uuid='{node.uuid}']")

    def _kept(self, node):
        return self._item(node).evaluate("(item) => item.keptSinceLoad === true")

    def _toggle_star(self, node):
        self._item(node).locator("[data-item-control='favorite']").click(force=True)

    def _names(self):
        return self.page.locator(ITEMS).evaluate_all(
            "(items) => items.map((item) => item.dataset.displayName)"
        )

    def _mark_kept(self):
        self.page.locator(ITEMS).evaluate_all(
            "(items) => items.forEach((item) => { item.keptSinceLoad = true; })"
        )

    def test_a_star_swaps_its_item_and_leaves_the_others_alone(self):
        for mode in ("list", "mosaic"):
            with self.subTest(mode=mode):
                FileFavorite.objects.filter(file=self.alpha).delete()
                self.listing_requests.clear()
                self._open(mode)

                self._toggle_star(self.alpha)

                expect(self._item(self.alpha)).to_have_attribute("data-favorite", "1")
                expect(
                    self._item(self.alpha).get_by_role(
                        "button", name="Remove from favorites"
                    )
                ).to_have_count(1)
                self.assertFalse(self._kept(self.alpha))
                self.assertTrue(self._kept(self.beta))
                self.assertTrue(self._kept(self.gamma))
                # One request, for that node alone.
                self.assertEqual(len(self.listing_requests), 1)
                self.assertIn(f"nodes={self.alpha.uuid}", self.listing_requests[0])
                self.assertTrue(
                    FileFavorite.objects.filter(
                        owner=self.owner, file=self.alpha
                    ).exists()
                )

    def test_the_swapped_star_can_be_taken_back(self):
        self._open()
        self._toggle_star(self.alpha)
        expect(self._item(self.alpha)).to_have_attribute("data-favorite", "1")

        self._toggle_star(self.alpha)

        expect(self._item(self.alpha)).to_have_attribute("data-favorite", "0")
        self.assertTrue(self._kept(self.beta))
        self.assertFalse(
            FileFavorite.objects.filter(owner=self.owner, file=self.alpha).exists()
        )

    def test_a_star_lost_under_the_favorites_filter_takes_its_item_out(self):
        for mode in ("list", "mosaic"):
            with self.subTest(mode=mode):
                for node in (self.beta, self.gamma):
                    FileFavorite.objects.get_or_create(owner=self.owner, file=node)
                self._open(mode)
                # The server filters: the body is rendered again with the two.
                self.page.evaluate(f"() => {{ {TABLE}.typeFilter = 'favorites'; }}")
                expect(self.page.locator(ITEMS)).to_have_count(2)
                self._mark_kept()
                self.listing_requests.clear()

                self._toggle_star(self.gamma)

                expect(self._item(self.gamma)).to_have_count(0)
                self.assertTrue(self._kept(self.beta))
                self.assertEqual(
                    [url for url in self.listing_requests if "nodes=" not in url], []
                )

    def test_a_star_moves_its_item_under_the_favorite_sort(self):
        FileFavorite.objects.filter(file=self.gamma).delete()
        FileFavorite.objects.create(owner=self.owner, file=self.beta)
        self._open()
        # The server sorts: the body is rendered again, the favorite first.
        self.page.evaluate(
            f"() => {{ {TABLE}.sortField = 'favorite'; {TABLE}.sortDir = 'desc'; }}"
        )
        expect(self.page.locator(ITEMS).first).to_have_attribute(
            "data-uuid", str(self.beta.uuid)
        )
        self._mark_kept()

        self._toggle_star(self.alpha)

        expect(self._item(self.alpha)).to_have_attribute("data-favorite", "1")
        # Both favorites ahead of the file left without a star, whichever way
        # the server breaks the tie between them.
        names = self._names()
        self.assertEqual(set(names[:2]), {"alpha.txt", "beta.txt"})
        self.assertEqual(names[2], "gamma.txt")
        self.assertTrue(self._kept(self.beta))
        self.assertTrue(self._kept(self.gamma))

    def test_a_star_survives_a_listing_read_before_it(self):
        """A render of the listing already on its way was read before the
        star, and lands over the item just placed: it is asked for again."""
        self._open()
        held = []

        def hold(route):
            # Rendered now, before the star; delivered after it.
            held.append((route, route.fetch()))

        def whole_listing(url):
            return urlsplit(url).path == "/files" and "nodes=" not in url

        self.page.route(whole_listing, hold)
        self.page.evaluate(f"() => {{ {TABLE}.reloadListing(); }}")
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(50)
        self.assertEqual(len(held), 1)

        self._toggle_star(self.alpha)
        expect(self._item(self.alpha)).to_have_attribute("data-favorite", "1")

        route, stale = held[0]
        route.fulfill(response=stale)

        # The stale render replaced every item, then the starred one again.
        expect(self._item(self.beta)).not_to_have_js_property("keptSinceLoad", True)
        expect(self._item(self.alpha)).to_have_attribute("data-favorite", "1")
        self.assertIn(
            f"nodes={self.alpha.uuid}", self.listing_requests[-1], self.listing_requests
        )

    def test_the_favorites_listing_is_rendered_again_without_the_item(self):
        self._open(query="?favorites=1", items=1)

        self._toggle_star(self.gamma)

        expect(self.page.locator(ITEMS)).to_have_count(0)
        expect(self.page.locator("#folder-browser")).to_contain_text("No favorites yet")
