"""E2E test: requests to an unknown URL return HTTP 404.

Guards against a URL-routing regression (e.g., a catch-all that
accidentally matches too much, or a misconfigured middleware that
converts every miss into a 500).
"""

from __future__ import annotations

from workspace.common.tests.e2e.base import PlaywrightTestCase


class NotFoundTests(PlaywrightTestCase):
    """Hitting an unknown URL yields a 404 response."""

    def test_unknown_url_returns_404(self):
        response = self.page.goto(
            f"{self.live_server_url}/this-path-really-should-not-exist",
        )
        assert response is not None, "Playwright returned no response"
        assert response.status == 404, (
            f"expected 404, got {response.status} at {self.page.url}"
        )

    def test_a_signed_out_visitor_gets_a_page_without_script_errors(self):
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        # Alpine throws what an expression raised from a timeout of its own, so
        # the page is settled one timeout after it has bound everything.
        self.page.add_init_script(
            "document.addEventListener('alpine:initialized', () => {"
            "  requestAnimationFrame(() => setTimeout(() => { window.__settled = true; }));"
            "});"
        )
        self.page.goto(f"{self.live_server_url}/this-path-really-should-not-exist")
        self.page.wait_for_function("window.__settled === true")
        self.assertEqual(errors, [])
