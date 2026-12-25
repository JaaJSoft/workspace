"""E2E cover for the timeline's grid keeping only the rows around the screen.

The JS tests pin which rows a pass lets go and what a stub asks for
(timeline_window.test.js); only a laid out page can prove the rest: that the
grid stays bounded over a long scroll, that nothing on screen moves when rows
and stubs trade places, and that a selection and the viewer still reach the
photos whose tiles left. An album sorted by hand and a public album link keep
every row. Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from django.core.cache import cache
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import FileFavorite
from workspace.photos.models import Album
from workspace.photos.services.album_sharing import create_link
from workspace.photos.services.albums import create_album
from workspace.photos.tests.images import make_photo
from workspace.users.services.settings import set_setting

TILES = "#timeline-grid [data-uuid]"
STUBS = "#timeline-grid [data-timeline-stub]"
VIEWER = "[data-file-viewer-inline]"

# What the grid holds and shows: every tile in grid order, the ones on
# screen with where they are, and how far the scroll can still go. `root` is
# the scroll container's id, none for a page that scrolls as a whole.
STATE = """(root) => {
  const scroller = root ? document.getElementById(root) : document.scrollingElement;
  const view = root ? scroller.getBoundingClientRect() : { top: 0, bottom: scroller.clientHeight };
  const key = (tile) => tile.dataset.uuid || tile.dataset.sharedPhoto;
  const tiles = Array.from(document.querySelectorAll('#timeline-grid [data-uuid], #timeline-grid [data-shared-photo]'));
  const shown = (el) => {
    const rect = el.getBoundingClientRect();
    return rect.bottom > view.top && rect.top < view.bottom;
  };
  return {
    tiles: tiles.map(key),
    onScreen: tiles.filter(shown).map((tile) => [key(tile), tile.getBoundingClientRect().top]),
    stubs: document.querySelectorAll('#timeline-grid [data-timeline-stub]').length,
    stubOnScreen: Array.from(document.querySelectorAll('#timeline-grid [data-timeline-stub]')).some(shown),
    top: scroller.scrollTop,
    atEnd: scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1,
    more: !!document.querySelector('#timeline-more [x-data]'),
  };
}"""

# A pass of the grid (200 ms after a scroll) and the reads it or the scroll
# started have landed by then on the live server.
SETTLE = 350
# A step of a walk through the listing: about a screen of the short window
# the tests open.
STEP = 340


class WindowTestCase(PlaywrightTestCase):
    """A library tall enough for the grid to let rows go: three photos a
    day, which fill a line at the largest tile size, on a short screen. A
    stub stands for sixty photos or more, so a hundred are the least that
    leave one behind."""

    ROOT = "photos-content"
    DAYS = 35

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="photographer")
        set_setting(self.user, "photos", "tile_size", 5)
        newest = datetime(2024, 3, 20, tzinfo=UTC)
        self.photos = [
            make_photo(
                self.user,
                f"d{day:02d}-{shot}.jpg",
                newest - timedelta(days=day) + timedelta(hours=12 - shot),
            )
            for day in range(self.DAYS)
            for shot in range(3)
        ]
        self.order = [str(photo.uuid) for photo in self.photos]
        self.rank = {uuid: rank for rank, uuid in enumerate(self.order)}
        self.page.set_viewport_size({"width": 1280, "height": 400})

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _open(self, path="/photos"):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_selector(TILES)

    def _tile(self, uuid):
        return self.page.locator(f'{TILES}[data-uuid="{uuid}"]')

    def _state(self):
        return self.page.evaluate(STATE, self.ROOT)

    def _scroll(self, by):
        self.page.evaluate(
            "([root, by]) => (root ? document.getElementById(root)"
            " : document.scrollingElement).scrollBy(0, by)",
            [self.ROOT, by],
        )

    def _jump(self, to):
        self.page.evaluate(
            "([root, to]) => (root ? document.getElementById(root)"
            " : document.scrollingElement).scrollTo(0, to)",
            [self.ROOT, to],
        )

    def _settled(self):
        """The grid once it has let go what it could and read back what the
        screen shows."""
        self.page.wait_for_timeout(SETTLE)
        self.page.wait_for_function(
            "(root) => (" + STATE + ")(root).stubOnScreen === false", arg=self.ROOT
        )
        return self._state()

    def _assert_in_order(self, state):
        """The grid holds photos of the listing in its order, none twice."""
        ranks = [self.rank[uuid] for uuid in state["tiles"]]
        self.assertEqual(ranks, sorted(set(ranks)))

    def _walk(self, by):
        """Scroll by steps of *by* to the end of the listing that way,
        checking at each step that the grid is in order and that nothing on
        screen moved while it let rows go and read others back. Returns the
        photos in the order the grid came to hold them, and the most tiles
        it held at once."""
        seen, most = [], 0
        for _ in range(400):
            before = self._state()
            self.page.wait_for_timeout(SETTLE)
            after = self._state()
            self.assertEqual(before["top"], after["top"])
            was = dict(before["onScreen"])
            for uuid, top in after["onScreen"]:
                if uuid in was:
                    self.assertAlmostEqual(top, was[uuid], delta=1, msg=uuid)
            self._assert_in_order(after)
            most = max(most, len(after["tiles"]))
            seen += [uuid for uuid in after["tiles"] if uuid not in seen]
            at_end = (
                after["atEnd"] and not after["more"] if by > 0 else not after["top"]
            )
            if at_end and not after["stubOnScreen"]:
                return seen, most
            self._scroll(by)
        raise AssertionError("the listing never ended")

    def _to_the_end(self, let_go=True):
        """Scrolled to the last photo, every page loaded on the way: with
        rows let go above, or with *let_go* False every row still there."""
        for _ in range(60):
            self._jump(10**9)
            state = self._settled()
            if state["atEnd"] and not state["more"]:
                if let_go:
                    # A pass lands late on a busy machine: waited for, where
                    # a grid that never lets go fails on the timeout.
                    self.page.wait_for_selector(STUBS, state="attached")
                    return self._state()
                self.assertEqual(state["stubs"], 0)
                self.assertEqual(state["tiles"], self.order)
                return state
        raise AssertionError("the listing never ended")


class BoundedGridTests(WindowTestCase):
    DAYS = 60

    def test_a_long_scroll_keeps_the_grid_bounded_and_nothing_moves(self):
        self._open()

        down, most_down = self._walk(STEP)

        # Every photo came into the grid once, in the listing's order.
        self.assertEqual(down, self.order)
        self.assertGreater(self._state()["stubs"], 0)
        up, most_up = self._walk(-STEP)

        self.assertEqual(sorted(up, key=self.rank.get), self.order)
        # A screen and two each side of it, plus less than a stub's worth of
        # rows waiting on each side: short of the 180 photos scrolled, and no
        # more for scrolling further.
        self.assertLess(max(most_down, most_up), 140)
        state = self._state()
        self.assertEqual(state["tiles"][:6], self.order[:6])
        self.assertEqual([uuid for uuid, _ in state["onScreen"]][:3], self.order[:3])
        # One header a month, and each day titled once.
        expect(self.page.locator("#timeline-grid [data-month]").first).to_have_text(
            "March 2024"
        )
        months = self.page.eval_on_selector_all(
            "#timeline-grid [data-month]", "els => els.map(el => el.dataset.month)"
        )
        self.assertEqual(len(months), len(set(months)))
        days = self.page.eval_on_selector_all(
            "#timeline-grid [data-day]", "els => els.map(el => el.dataset.day)"
        )
        self.assertEqual(len(days), len(set(days)))


class TimelineWindowTests(WindowTestCase):
    def test_a_jump_reads_back_the_rows_it_lands_on(self):
        self._open()
        end = self._to_the_end()
        self.assertEqual(end["tiles"][-3:], self.order[-3:])

        self._jump(0)
        top = self._settled()

        self.assertEqual([uuid for uuid, _ in top["onScreen"]][:3], self.order[:3])
        self._assert_in_order(top)
        # The scroll kept its length: the rows let go are still accounted for.
        self._jump(10**9)
        back = self._settled()
        self.assertEqual(back["tiles"][-3:], self.order[-3:])
        self.assertEqual(back["top"], end["top"])

    def test_the_grid_follows_the_tile_size_with_rows_let_go(self):
        self._open()
        self._to_the_end()

        # Smaller tiles: every height the stubs hold is now off.
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.get_by_title("Tile size").fill("1")
        self.page.wait_for_function(
            "(sel) => document.querySelector(sel).offsetWidth === 96", arg=TILES
        )
        self.page.set_viewport_size({"width": 1280, "height": 400})
        seen = []
        for _ in range(400):
            state = self._settled()
            self._assert_in_order(state)
            seen += [uuid for uuid in state["tiles"] if uuid not in seen]
            if not state["top"]:
                break
            self._scroll(-STEP)

        self.assertEqual(sorted(seen, key=self.rank.get), self.order)
        self.assertEqual(self._state()["tiles"][:6], self.order[:6])

    def _select(self, uuid):
        tile = self._tile(uuid)
        tile.scroll_into_view_if_needed()
        tile.hover()
        tile.locator("[data-select]").click()

    def _select_far_apart(self):
        """Two photos selected ten days apart, the newest last: the grid
        keeps the row holding the focus, the newest's, and the other one's
        is free to go. Returns the uuid of the one whose tile leaves."""
        gone, kept = self.order[30], self.order[0]
        self._select(gone)
        self._select(kept)
        expect(self.page.locator("[data-selection-count]")).to_have_text("2 selected")
        self._to_the_end()
        expect(self._tile(gone)).to_have_count(0)
        return gone

    def _bring_back(self, uuid):
        """Scroll down from the top until the grid holds the photo again."""
        self._jump(0)
        for _ in range(60):
            self._settled()
            if self._tile(uuid).count():
                return self._tile(uuid)
            self._scroll(STEP)
        raise AssertionError("the photo never came back")

    def test_a_selection_outlives_its_tiles(self):
        self._open()
        gone = self._select_far_apart()
        count = self.page.locator("[data-selection-count]")
        expect(count).to_have_text("2 selected")

        # A row coming back shows the selection it held, and no more.
        expect(self._bring_back(gone)).to_have_attribute("data-selected", "1")
        expect(self._tile(self.order[31])).to_have_attribute("data-selected", "0")

        # A range from the last photo picked, at the top, to one at the end
        # takes every photo between them, through the rows the grid let go.
        self._to_the_end()
        self._tile(self.order[-1]).click(modifiers=["Shift"])
        expect(count).to_have_text(f"{len(self.order)} selected")

    def test_a_photo_selected_before_its_row_left_is_still_acted_on(self):
        self._open()
        gone = self._select_far_apart()
        bar = self.page.locator("[data-selection-bar]")

        bar.get_by_role("button", name="Add to favorites", exact=True).click()

        expect(bar).to_be_hidden()
        self.assertEqual(
            set(
                FileFavorite.objects.filter(owner=self.user).values_list(
                    "file_id", flat=True
                )
            ),
            {self.photos[0].pk, self.photos[30].pk},
        )
        expect(self._bring_back(gone)).to_have_attribute("data-favorite", "1")

    def test_the_viewer_steps_through_the_rows_the_grid_let_go(self):
        self._open()
        self._to_the_end()
        start = len(self.order) - 1
        self._tile(self.order[start]).locator("[data-tile-open]").click()
        viewer = self.page.locator(VIEWER)
        expect(viewer.locator("h3")).to_have_text(self.photos[start].name)
        pager = viewer.locator("[data-viewer-pager] span")
        expect(pager).to_have_text(f"{start + 1} / {len(self.order)}")

        # Up past the rows kept above the screen, into the ones let go.
        steps = 70
        for step in range(1, steps + 1):
            self.page.keyboard.press("ArrowLeft")
            expect(viewer.locator("h3")).to_have_text(self.photos[start - step].name)
        expect(pager).to_have_text(f"{start - steps + 1} / {len(self.order)}")

        viewer.get_by_role("button", name="Close").click()
        expect(viewer).to_be_hidden()
        expect(self._tile(self.order[start - steps])).to_be_in_viewport()
        self._assert_in_order(self._state())


class AlbumWindowTests(WindowTestCase):
    def test_an_album_sorted_by_date_lets_rows_go_and_reads_them_back(self):
        album = create_album(self.user, "Trip", files=self.photos)
        self._open(f"/photos/albums/{album.uuid}")
        end = self._to_the_end()
        self.assertEqual(end["tiles"][-3:], self.order[-3:])

        self._jump(0)
        top = self._settled()

        self.assertEqual([uuid for uuid, _ in top["onScreen"]][:3], self.order[:3])
        self._assert_in_order(top)

    def test_an_album_sorted_by_hand_keeps_every_row(self):
        # Its order moves under an open page: a stretch read again would be
        # the photos now between two places, not the ones that left.
        album = create_album(
            self.user, "Trip", files=self.photos, sort_mode=Album.SortMode.MANUAL
        )
        self._open(f"/photos/albums/{album.uuid}")

        self._to_the_end(let_go=False)


class SharedAlbumTests(WindowTestCase):
    """The page of a public album link, which scrolls as a whole: its tiles
    do not say when their photos were taken, so it has no row to read again
    and keeps them all."""

    ROOT = None

    def test_a_linked_album_keeps_every_row(self):
        album = create_album(self.user, "Trip", files=self.photos)
        link = create_link(album, acting_user=self.user)
        self.page.goto(f"{self.live_server_url}/photos/shared/{link.token}")
        self.page.wait_for_selector("#timeline-grid [data-shared-photo]")

        self._to_the_end(let_go=False)
        self._jump(0)

        self.assertEqual(self._settled()["tiles"], self.order)
