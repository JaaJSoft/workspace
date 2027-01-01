"""The offline and 500 pages know nothing of the user's theme setting, so they
follow the light or dark mode of the system."""

from django.template.loader import render_to_string

from workspace.common.tests.e2e.base import PlaywrightTestCase


class StandalonePageThemeTests(PlaywrightTestCase):
    def _color_scheme(self, template, system):
        self.page.emulate_media(color_scheme=system)
        url = f"{self.live_server_url}/standalone-page"
        self.page.route(
            url,
            lambda route: route.fulfill(
                content_type="text/html", body=render_to_string(template)
            ),
        )
        self.page.goto(url)
        return self.page.evaluate(
            "getComputedStyle(document.documentElement).colorScheme"
        )

    def test_the_page_follows_the_system(self):
        for template in ("core/offline.html", "500.html"):
            for system in ("light", "dark"):
                with self.subTest(template=template, system=system):
                    self.assertEqual(self._color_scheme(template, system), system)
