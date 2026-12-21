import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Tailwind's content scanner never reads .py files, so a `fill-*`/`stroke-*`
# class built as a plain string in a chart service only exists in the
# compiled bundle because scripts/frontend/input.css lists it as an inline source.
# This test closes the loop: every such literal found in the services must
# resolve to an actual rule in the built CSS.
_CLASS_RE = re.compile(r"\b(?:fill|stroke)-[a-z][a-z0-9-]*(?:/\d+)?\b")
# SVG properties with the same prefix, which a service writing SVG names
# (ai/services/drawing.py): Tailwind has no class of these names.
_SVG_PROPERTIES = frozenset(
    {
        "fill-opacity",
        "fill-rule",
        "stroke-dasharray",
        "stroke-dashoffset",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "stroke-opacity",
        "stroke-width",
    }
)


def _chart_service_files():
    root = Path(settings.BASE_DIR) / "workspace"
    yield root / "common" / "charts.py"
    yield from root.glob("*/services/*.py")


class ChartClassesCompiledTests(SimpleTestCase):
    def test_every_chart_css_class_is_in_the_compiled_bundle(self):
        css_path = Path(settings.BASE_DIR) / "workspace/common/static/css/app.css"
        css = css_path.read_text(encoding="utf-8")

        classes = set()
        for path in _chart_service_files():
            if not path.is_file():
                continue
            found = _CLASS_RE.findall(path.read_text(encoding="utf-8"))
            classes.update(set(found) - _SVG_PROPERTIES)

        self.assertTrue(classes, "expected at least one fill-/stroke- class literal")
        missing = [
            cls for cls in sorted(classes) if f".{cls.replace('/', '\\/')}" not in css
        ]
        self.assertEqual(
            missing,
            [],
            f"classes missing from the compiled bundle (extend the @source inline lists in "
            f"scripts/frontend/input.css and run npm run build:css): {missing}",
        )
