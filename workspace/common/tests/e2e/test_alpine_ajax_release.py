"""E2E: an element alpine-ajax swaps out of the page can be collected.

alpine-ajax keeps each target of a request until it renders it, and the
vendored bundle is built so that it lets go of the element a swap replaced
(scripts/frontend/build-alpine.mjs). A bundle built without that keeps every
replaced element, and the whole subtree it held, for the life of the page.

The page under test is served by the test itself, so it holds nothing but
Alpine and the swap.

Skipped unless E2E=1.
"""

from __future__ import annotations

import itertools

from django.templatetags.static import static
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.common.tests.e2e.garbage import released, watch

PAGE = """<!DOCTYPE html>
<html>
  <head><script defer src="{alpine}"></script></head>
  <body x-data>
    <a id="swap" href="/swap/next" x-target="box">Swap</a>
    <a id="drop" href="/swap/empty" x-target="box">Drop</a>
    <div id="box"><p>first</p></div>
  </body>
</html>"""

NEXT = '<div id="box"><p>{n}</p></div>'


class AlpineAjaxReleaseTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        swaps = itertools.count(1)
        self.context.route(
            f"{self.live_server_url}/swap/page",
            lambda route: route.fulfill(
                content_type="text/html",
                body=PAGE.format(alpine=static("ui/js/vendor/alpine/alpine.js")),
            ),
        )
        self.context.route(
            f"{self.live_server_url}/swap/next",
            lambda route: route.fulfill(
                content_type="text/html", body=NEXT.format(n=f"swap {next(swaps)}")
            ),
        )
        self.context.route(
            f"{self.live_server_url}/swap/empty",
            lambda route: route.fulfill(
                content_type="text/html", body="<p>nothing</p>"
            ),
        )
        self.page.goto(f"{self.live_server_url}/swap/page")
        self.page.wait_for_function("document.body._x_dataStack !== undefined")

    def test_a_replaced_target_is_released(self):
        watch(self.page, "#box", "first")

        self.page.locator("#swap").click()
        expect(self.page.locator("#box")).to_have_text("swap 1")
        self.page.locator("#swap").click()
        expect(self.page.locator("#box")).to_have_text("swap 2")

        self.assertTrue(
            released(self.page, "first"), "the replaced #box is still reachable"
        )

    def test_a_target_the_response_lacks_is_released(self):
        watch(self.page, "#box", "first")

        self.page.locator("#drop").click()
        expect(self.page.locator("#box")).to_have_count(0)

        self.assertTrue(
            released(self.page, "first"), "the removed #box is still reachable"
        )
