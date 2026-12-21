"""SVG documents read without trusting them: parsed with no entity and no
external reference, drawn to a bounded number of pixels."""

import re

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
SVG_MIME_TYPE = "image/svg+xml"

_NUMBER = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)\s*(?:px)?\s*$")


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
    if root.tag != f"{{{SVG_NAMESPACE}}}svg":
        raise SvgError(
            f'its root is not an <svg> element in the namespace "{SVG_NAMESPACE}"'
        )
    return root


def plain_length(value):
    """*value*, a length attribute, as a number when it is a plain one (``120``,
    ``120px``), else None: a percentage or a unit depends on where it is shown."""
    match = _NUMBER.match(value or "")
    return float(match.group(1)) if match else None


def view_box(root):
    """``(min_x, min_y, width, height)`` of *root*'s viewBox, or None when it
    has none or one that draws nothing."""
    parts = (root.get("viewBox") or "").replace(",", " ").split()
    try:
        box = tuple(float(part) for part in parts)
    except ValueError:
        return None
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0:
        return None
    return box


def _proportions(root):
    width, height = plain_length(root.get("width")), plain_length(root.get("height"))
    if width and height:
        return width, height
    box = view_box(root)
    return (box[2], box[3]) if box else (1.0, 1.0)


def rasterize_svg(data, *, max_side=1024):
    """A PNG of *data* on white, its longest side *max_side* pixels.

    The size is fixed here and never read from the document, so a drawing
    declaring itself 100000 pixels wide costs what any other does. Nothing
    outside the document is fetched: cairosvg's safe mode reads data URLs only.
    """
    import cairosvg

    width, height = _proportions(parse_svg(data))
    scale = max_side / max(width, height)
    try:
        return cairosvg.svg2png(
            bytestring=data,
            output_width=max(1, round(width * scale)),
            output_height=max(1, round(height * scale)),
            background_color="white",
        )
    except Exception as exc:
        # cairosvg reports a document it cannot draw with whatever its code
        # happened to raise (KeyError, ZeroDivisionError, cairo.Error...).
        raise SvgError(f"it could not be drawn ({type(exc).__name__}: {exc})") from None
