"""The viewport's size has one reader: ``common/static/ui/js/safe_viewport.js``.

A page spans the whole screen, so ``window.innerHeight`` counts what a phone's
gesture bar covers and ``window.innerWidth`` what a notch does. A panel placed
against them puts its last entry under a system bar. Every module once clamped
its own menu that way, sixteen times over, each with its own margin and half of
them against a guessed height.

A context menu keeps itself in view now (``.floating-panel``, on
``ui/partials/context_menu_panel.html``): its script hands it the point it
opens at and nothing else. A panel a script still has to place, because it
picks a side of its trigger, asks ``safeViewport()``.
"""

import re
from pathlib import Path

from django.test import SimpleTestCase

WORKSPACE = Path(__file__).resolve().parents[2]
OWNER = WORKSPACE / "common" / "static" / "ui" / "js" / "safe_viewport.js"

FORBIDDEN = re.compile(r"\binner(Width|Height)\b")


def _authored_sources():
    for suffix in ("*.html", "*.js"):
        for path in WORKSPACE.rglob(suffix):
            parts = set(path.relative_to(WORKSPACE).parts)
            if not parts & {"templates", "static"}:
                continue
            if parts & {"vendor", "tests", "node_modules"}:
                continue
            if path == OWNER:
                continue
            yield path


class ViewportReadsTests(SimpleTestCase):
    def test_no_module_measures_the_viewport_itself(self):
        offenders = [
            f"{path.relative_to(WORKSPACE)}:{number}: {line.strip()}"
            for path in _authored_sources()
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            )
            if FORBIDDEN.search(line)
        ]

        self.assertEqual(
            offenders,
            [],
            "Hand the panel the point it opens at (ui/partials/context_menu_panel.html), "
            "or ask safeViewport() when a script has to place it",
        )

    def test_the_owner_still_reads_what_this_test_forbids(self):
        source = OWNER.read_text(encoding="utf-8")

        self.assertIn("window.innerWidth", source)
        self.assertIn("window.innerHeight", source)
