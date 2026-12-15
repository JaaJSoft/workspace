"""The vault's sidebar: the desktop rail and the off-canvas drawer below lg.

The vault's counterpart of ``core/tests/e2e/test_sidebar_first_paint.py`` and
``test_sidebar_rail_first_paint.py``. Those load each module's page and watch
its ``<aside>`` from the parser on, which the vault cannot take part in: its
sidebar exists only once a vault is unlocked in the page (an ``x-if``), and
the keys that unlock it live in that page alone, so a plain load never shows
one. These cases walk to an open vault the way a person does and watch the
aside from the moment it is inserted instead.

What they pin down is the same: the aside is inserted at its final width and
never painted at another, nothing sticks out of the 64px rail, and below lg
the listing has the whole screen while the hamburger slides the full sidebar
over it, whatever the desktop preference says.
"""

from playwright.sync_api import expect

from workspace.users.services.settings import set_setting
from workspace.vault.tests.e2e.test_browser import SIDEBAR, VaultBrowserCase

DESKTOP = {"width": 1280, "height": 900}
PHONE = {"width": 390, "height": 844}
RAIL = 64  # w-16
FULL = 288  # w-72

# Installed before any script of each document. Every width the aside is
# painted at (a requestAnimationFrame sampler), and the widest overflow past
# its right edge any visible descendant has at any DOM mutation or frame -
# including the mutation that inserts it, before the browser could paint it.
OBSERVER = """
window.__aside = { widths: [], overflow: 0, offenders: [] };
window.__asideMeasure = () => {
  const aside = document.querySelector('.drawer-side aside');
  if (!aside) return;
  const box = aside.getBoundingClientRect();
  const widths = window.__aside.widths;
  const width = Math.round(box.width);
  if (widths[widths.length - 1] !== width) widths.push(width);
  for (const el of aside.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0) continue;
    if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true,
                              opacityProperty: true, visibilityProperty: true })) continue;
    const over = Math.round(r.right - box.right);
    if (over > window.__aside.overflow) {
      window.__aside.overflow = over;
      window.__aside.offenders.push(
        el.tagName.toLowerCase() + '.' + el.className + ' +' + over + 'px');
    }
  }
};
new MutationObserver(() => window.__asideMeasure())
  .observe(document, { childList: true, subtree: true, attributes: true });
(function sample() {
  window.__asideMeasure();
  if (performance.now() < 120000) requestAnimationFrame(sample);
})();
"""

ASIDE_BOX = """() => {
  const r = document.querySelector('.drawer-side aside').getBoundingClientRect();
  return { x: Math.round(r.x), right: Math.round(r.right), width: Math.round(r.width) };
}"""


class VaultSidebarTests(VaultBrowserCase):
    def setUp(self):
        super().setUp()
        self.context.add_init_script(OBSERVER)

    def _open_on(self, viewport):
        self.page.set_viewport_size(viewport)
        self._onboard()
        self._unlock()
        self.page.wait_for_selector(
            ".drawer-side aside", state="attached", timeout=30000
        )
        self.page.wait_for_url("**/vault/*", timeout=30000)
        # Long enough for every binding to settle and a transition to end.
        self.page.wait_for_timeout(1000)

    def _aside(self):
        return self.page.locator(f"{SIDEBAR} aside")

    def _seen(self):
        return self.page.evaluate("window.__aside")

    def _wait_for_aside(self, condition):
        self.page.wait_for_function(
            f"() => {{ const r = document.querySelector('.drawer-side aside')"
            f".getBoundingClientRect(); return {condition}; }}",
            timeout=5000,
        )

    # ---- desktop ----------------------------------------------------------

    def test_the_expanded_sidebar_is_inserted_at_its_width(self):
        self._open_on(DESKTOP)
        seen = self._seen()
        self.assertEqual(seen["widths"], [FULL], seen)
        self.assertLessEqual(seen["overflow"], 1, seen)
        expect(self._aside().get_by_text("All entries", exact=True)).to_be_visible()

    def test_the_collapsed_preference_is_inserted_as_the_rail(self):
        set_setting(self.user, "vault", "sidebar_collapsed", True)
        self._open_on(DESKTOP)
        seen = self._seen()
        # Nothing sticks out of the rail at any mutation or frame since the
        # aside was inserted, and it was never painted at another width.
        self.assertEqual(seen["widths"], [RAIL], seen)
        self.assertLessEqual(seen["overflow"], 1, seen)
        expect(self._aside().get_by_text("All entries", exact=True)).to_be_hidden()

    def test_the_rail_expands_and_collapses_again(self):
        # The static classes are a first-paint aid only: once bound, the
        # toggle must still bring the labels back and take them away.
        set_setting(self.user, "vault", "sidebar_collapsed", True)
        self._open_on(DESKTOP)
        self.page.get_by_role("button", name="Expand sidebar").click()
        self._wait_for_aside(f"Math.round(r.width) === {FULL}")
        expect(self._aside().get_by_text("All entries", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="Collapse sidebar").click()
        self._wait_for_aside(f"Math.round(r.width) === {RAIL}")
        expect(self._aside().get_by_text("All entries", exact=True)).to_be_hidden()
        self.page.evaluate("window.__aside.overflow = 0; window.__asideMeasure()")
        self.assertLessEqual(self._seen()["overflow"], 1, self._seen())

    # ---- phone ------------------------------------------------------------

    def test_a_phone_gets_the_listing_and_a_hamburger_for_the_full_sidebar(self):
        # The collapsed preference is a desktop one: on a phone the drawer
        # slides over the listing, which leaves room for the labels, and a
        # 64px rail would only be in the way.
        set_setting(self.user, "vault", "sidebar_collapsed", True)
        self._open_on(PHONE)

        content = self.page.locator(".drawer-content").bounding_box()
        self.assertEqual(
            (round(content["x"]), round(content["width"])), (0, PHONE["width"])
        )
        expect(self._aside()).to_be_hidden()
        self.assertLessEqual(self.page.evaluate(ASIDE_BOX)["right"], 0)

        self.page.locator("[aria-label='Open menu']").click()
        self._wait_for_aside("Math.round(r.x) === 0")
        box = self.page.evaluate(ASIDE_BOX)
        self.assertEqual((box["x"], box["width"]), (0, FULL), box)
        expect(self._aside().get_by_text("Favorites", exact=True)).to_be_visible()

        # Choosing a view lands on it rather than leaving the drawer over it.
        self._aside().get_by_text("Favorites", exact=True).click()
        self._wait_for_aside("Math.round(r.right) <= 0")
        expect(self.page.locator("h1.page-title")).to_have_text("Favorites")
