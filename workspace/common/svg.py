"""SVG documents read without trusting them: parsed with no entity and no
external reference, drawn to a bounded number of pixels."""

import math
import subprocess
import sys
from pathlib import Path

import regex
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
SVG_MIME_TYPE = "image/svg+xml"
# Seconds: a drawing takes well under one, a detailed map a few.
RASTER_TIMEOUT = 10
# Bytes of data the drawing process may hold: a drawing peaks around 40 MB,
# while an SVG nested gzipped in a data URL inflates past 1.9 GB in 4 seconds.
RASTER_MEMORY = 256 * 1024 * 1024

_DRAW_SCRIPT = Path(__file__).with_name("svg_draw.py")

# Each character can only be read one way: a pattern that splits a run of
# digits or spaces between two quantifiers takes seconds on 20 000 of them.
_NUMBER = regex.compile(
    r"^\s*((?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:e[+-]?[0-9]+)?)"
    r"\s*(?:(px|in|cm|mm|pt|pc)\s*)?$",
    regex.IGNORECASE,
)
# CSS pixels per absolute unit.
_UNITS = {
    "": 1,
    "px": 1,
    "in": 96,
    "cm": 96 / 2.54,
    "mm": 96 / 25.4,
    "pt": 4 / 3,
    "pc": 16,
}


class SvgError(ValueError):
    """An SVG that cannot be read or drawn. The message says why, in English.

    *line* is the line of the document where parsing stopped, when it did.
    """

    def __init__(self, message, line=None):
        super().__init__(message)
        self.line = line


def parse_svg(data):
    """The root element of the SVG document *data* (bytes or text)."""
    try:
        root = fromstring(data, forbid_entities=True, forbid_external=True)
    except ParseError as exc:
        raise SvgError(
            f"it is not well-formed XML ({exc})", line=exc.position[0]
        ) from None
    except DefusedXmlException:
        raise SvgError("it declares entities, which are not allowed") from None
    except (LookupError, ValueError) as exc:
        # An encoding the declaration names and expat cannot read (UTF-32, or
        # one Python does not know).
        raise SvgError(f"its encoding cannot be read ({exc})") from None
    if root.tag != f"{{{SVG_NAMESPACE}}}svg":
        raise SvgError(
            f'its root is not an <svg> element in the namespace "{SVG_NAMESPACE}"'
        )
    return root


def plain_length(value):
    """*value*, a length attribute, in CSS pixels when it is an absolute one
    (``120``, ``120px``, ``2in``, ``5cm``), else None: a percentage or an
    ``em`` depends on where the document is shown."""
    match = _NUMBER.match(value or "")
    if match is None:
        return None
    number = float(match.group(1)) * _UNITS[(match.group(2) or "").lower()]
    return number if math.isfinite(number) else None


def view_box(root):
    """``(min_x, min_y, width, height)`` of *root*'s viewBox, or None when it
    has none or one that draws nothing."""
    parts = (root.get("viewBox") or "").replace(",", " ").split()
    try:
        box = tuple(float(part) for part in parts)
    except ValueError:
        return None
    if len(box) != 4 or not all(map(math.isfinite, box)):
        return None
    if box[2] <= 0 or box[3] <= 0:
        return None
    return box


def fit_size(width, height, side):
    """``(width, height)`` in whole pixels, in the proportions of *width* by
    *height* (both positive), the longer of the two *side*.

    Scaled by the ratio of the shorter to the longer, never above 1: the
    inverse overflows to infinity for a length of 1e-320.
    """
    if width >= height:
        return side, max(1, round(side * (height / width)))
    return max(1, round(side * (width / height))), side


def _proportions(root):
    width, height = plain_length(root.get("width")), plain_length(root.get("height"))
    if width and height:
        return width, height
    box = view_box(root)
    return (box[2], box[3]) if box else (1.0, 1.0)


def rasterize_svg(data, *, max_side=1024, timeout=RASTER_TIMEOUT):
    """A PNG of *data* on white, its longest side *max_side* pixels.

    The size is fixed here and never read from the document, so a drawing
    declaring itself 100000 pixels wide costs what any other does. Nothing
    outside the document is fetched: cairosvg's safe mode reads data URLs only.

    It is drawn in a process of its own, stopped after *timeout* seconds and
    held to ``RASTER_MEMORY``: a few hundred bytes of ``<use>`` copying each
    other, a marker on each of a path's thousand vertices or a pattern filling
    a pattern keep cairosvg busy for minutes, a gzipped SVG nested in a data
    URL inflates to gigabytes, and only a clock and a cap bound every way of
    doing it. A crash of cairo on a malformed document ends that process, not
    the caller.
    """
    root = parse_svg(data)
    size = [str(pixels) for pixels in fit_size(*_proportions(root), max_side)]
    try:
        drawn = subprocess.run(
            [sys.executable, "-I", str(_DRAW_SCRIPT), *size, str(RASTER_MEMORY)],
            input=data,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise SvgError(f"drawing it takes more than {timeout} seconds") from None
    if drawn.returncode != 0:
        # cairosvg reports a document it cannot draw with whatever its code
        # happened to raise: the last line of the traceback says what.
        lines = drawn.stderr.decode(errors="replace").strip().splitlines()
        reason = lines[-1][:200] if lines else f"exit status {drawn.returncode}"
        raise SvgError(f"it could not be drawn ({reason})")
    return drawn.stdout
