"""The navbar's search on a phone: a full-screen overlay under a panel.

The overlay is ``fixed inset-0`` inside the navbar, so any ancestor that
becomes a containing block for fixed descendants (``backdrop-filter``,
``filter``, ``transform``) shrinks it to the navbar's height: the page below
the panel is neither dimmed nor a tap target that closes the search.
"""

from workspace.common.tests.e2e.base import TOUCH_CONTEXT, PlaywrightTestCase

OVERLAY = '.navbar [x-show="mobileSearchOpen"]'


class MobileSearchOverlayTests(PlaywrightTestCase):
    CONTEXT_OPTIONS = TOUCH_CONTEXT

    def setUp(self):
        super().setUp()
        self.login_as(self.create_user(username="alice"))
        self.page.goto(f"{self.live_server_url}/")
        self.page.wait_for_selector(".navbar")
        self.page.locator(".navbar button.sm\\:hidden").first.tap()
        self.page.locator(OVERLAY).wait_for(state="visible")

    def test_the_overlay_covers_the_whole_viewport(self):
        box = self.page.locator(OVERLAY).bounding_box()
        viewport = TOUCH_CONTEXT["viewport"]
        self.assertEqual(
            (box["x"], box["y"], box["width"], box["height"]),
            (0, 0, viewport["width"], viewport["height"]),
        )

    def test_a_tap_below_the_panel_closes_the_search(self):
        viewport = TOUCH_CONTEXT["viewport"]
        self.page.touchscreen.tap(viewport["width"] / 2, viewport["height"] - 40)
        self.page.locator(OVERLAY).wait_for(state="hidden")
