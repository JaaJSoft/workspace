"""Icons are drawn through ``common/static/ui/js/lucide.js``, never ``lucide.createIcons``.

Lucide's own ``createIcons`` goes over its whole icon set on every call
(``Object.values`` of some two thousand icons) and builds each svg from
scratch, so it costs about a quarter of a millisecond however few icons the
root holds. A custom element calling it from ``connectedCallback`` pays that
once per element: once per message group of a conversation, per tool call of
a reply, per alert. ``LucideUtils.draw(root)`` draws the same markup from a
per-icon template (``common/tests/e2e/test_lucide_icons.py`` holds the two
to one output) for a few microseconds per root, 14 to 38 times less.
"""

import re
from pathlib import Path

from django.test import SimpleTestCase

WORKSPACE = Path(__file__).resolve().parents[2]
# The service worker's offline page loads the Lucide bundle alone, without
# the helper, and draws its two icons once.
STANDALONE = (WORKSPACE / "core" / "templates" / "core" / "offline.html",)

COMMENTS = re.compile(
    r"/\*.*?\*/"
    r"|(?<![:\w'\"\\])//[^\n]*"
    r"|<!--.*?-->"
    r"|\{#.*?#\}"
    r"|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}",
    re.DOTALL,
)
CALL = re.compile(r"\blucide\.createIcons\b")


def _calls(source):
    """The lines of ``source`` that reach ``lucide.createIcons`` outside a comment."""
    code = COMMENTS.sub(lambda match: "\n" * match.group().count("\n"), source)
    return [
        (number, line.strip())
        for number, line in enumerate(code.splitlines(), start=1)
        if CALL.search(line)
    ]


def _authored_sources():
    for suffix in ("*.html", "*.js"):
        for path in WORKSPACE.rglob(suffix):
            parts = set(path.relative_to(WORKSPACE).parts)
            if not parts & {"templates", "static"}:
                continue
            if parts & {"vendor", "tests", "node_modules"}:
                continue
            if path in STANDALONE:
                continue
            yield path


class LucideCreateIconsTests(SimpleTestCase):
    def test_no_page_or_element_draws_through_lucide_create_icons(self):
        offenders = [
            f"{path.relative_to(WORKSPACE)}:{number}: {line}"
            for path in _authored_sources()
            for number, line in _calls(path.read_text(encoding="utf-8"))
        ]

        self.assertEqual(
            offenders,
            [],
            "Draw with LucideUtils.draw(root), or leave it to the page's icon observer",
        )

    def test_a_call_is_found_and_a_comment_naming_one_is_not(self):
        source = "\n".join(
            [
                "// lucide.createIcons() goes over its whole icon set",
                "/* lucide.createIcons({ root }) */",
                "{# lucide.createIcons() does not process nodes #}",
                "{% comment %}Inline SVG on purpose: lucide.createIcons()",
                "  does not process nodes{% endcomment %}",
                "<!-- lucide.createIcons() -->",
                "fetch('https://example.org/'); lucide.createIcons({ root: this });",
            ]
        )

        self.assertEqual(
            _calls(source),
            [(7, "fetch('https://example.org/'); lucide.createIcons({ root: this });")],
        )
