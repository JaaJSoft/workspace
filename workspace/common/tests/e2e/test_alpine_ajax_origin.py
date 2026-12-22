"""E2E: alpine-ajax renders this site's pages and nobody else's.

It fetches the URL it is given and merges the answer into the page as markup,
scripts of an ``onerror`` included. The vendored bundle is built so that it
only does with an answer of the page's own origin
(scripts/frontend/build-alpine.mjs).

The pages under test are served by the test itself.

Skipped unless E2E=1.
"""

from __future__ import annotations

from django.templatetags.static import static
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase

ELSEWHERE = "https://elsewhere.test/box"

PAGE = """<!DOCTYPE html>
<html>
  <head><script defer src="{alpine}"></script></head>
  <body x-data>
    <button id="own" @click="$ajax('/origin/box', {{ target: 'box' }})">Own</button>
    <button id="other" @click="$ajax('{elsewhere}', {{ target: 'box' }}).catch(() => {{ window.refused = true; }})">Other</button>
    <button id="data" @click="$ajax('data:text/html,<p id=box>data</p>', {{ target: 'box' }}).catch(() => {{ window.refused = true; }})">Data</button>
    <p id="box">first</p>
  </body>
</html>"""


class AlpineAjaxOriginTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        page = PAGE.format(
            alpine=static("ui/js/vendor/alpine/alpine.js"), elsewhere=ELSEWHERE
        )
        self._serve("/origin/page", body=page)
        self._serve("/origin/box", body='<p id="box">own</p>')
        # As open to other sites as a server can be.
        self.context.route(
            ELSEWHERE,
            lambda route: route.fulfill(
                content_type="text/html",
                body='<p id="box">elsewhere</p>',
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "*",
                },
            ),
        )
        self.page.goto(f"{self.live_server_url}/origin/page")
        self.page.wait_for_function("document.body._x_dataStack !== undefined")

    def _serve(self, path, body):
        self.context.route(
            f"{self.live_server_url}{path}",
            lambda route: route.fulfill(content_type="text/html", body=body),
        )

    def test_a_page_of_this_site_is_rendered(self):
        self.page.locator("#own").click()
        expect(self.page.locator("#box")).to_have_text("own")

    def test_another_origin_is_not(self):
        for trigger in ("other", "data"):
            with self.subTest(trigger):
                self.page.evaluate("window.refused = false")
                self.page.locator(f"#{trigger}").click()
                self.page.wait_for_function("window.refused")
                expect(self.page.locator("#box")).to_have_text("first")
