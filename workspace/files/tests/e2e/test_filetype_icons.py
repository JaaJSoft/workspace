"""E2E: every icon the file type registry answers is one Lucide draws.

The registry names its icons in Python and the vendored Lucide build draws
them in the browser. A name the build does not know leaves the listing row
and the mosaic tile without an icon, and nothing fails: only the build
knows its names, so the check runs against it.
"""

from __future__ import annotations

from django.conf import settings

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.services.detection import get_all_labels
from workspace.files.services.filetype import get_icon

STATIC = settings.BASE_DIR / "workspace" / "common" / "static" / "ui" / "js"


class FileTypeIconTests(PlaywrightTestCase):
    def test_lucide_draws_every_icon_of_the_registry(self):
        # An unknown label answers the registry's fallback icon.
        icons = sorted({get_icon(label) for label in get_all_labels()} | {get_icon("")})
        self.page.set_content("<!doctype html><html><body></body></html>")
        self.page.add_script_tag(path=str(STATIC / "vendor" / "lucide" / "lucide.js"))
        self.page.add_script_tag(path=str(STATIC / "lucide.js"))

        undrawn = self.page.evaluate(
            """(names) => names.filter((name) => {
              const host = document.createElement('div');
              const placeholder = document.createElement('i');
              placeholder.setAttribute('data-lucide', name);
              host.appendChild(placeholder);
              window.LucideUtils.draw(host);
              return !(host.firstElementChild instanceof SVGElement);
            })""",
            icons,
        )

        self.assertGreater(len(icons), 10)
        self.assertEqual(undrawn, [])
