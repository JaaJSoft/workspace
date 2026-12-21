"""SVG documents read without trusting them: parsed with no entity and no
external reference, drawn to a bounded number of pixels."""

import re

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
SVG_MIME_TYPE = "image/svg+xml"
# A drawing a person makes holds hundreds of elements, a detailed map thousands.
MAX_DRAWN_ELEMENTS = 20_000

_USE = f"{{{SVG_NAMESPACE}}}use"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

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


def _referenced(element, by_id):
    if element.tag != _USE:
        return None
    target = element.get("href") or element.get(_XLINK_HREF) or ""
    return by_id.get(target[1:]) if target.startswith("#") else None


def check_drawing_cost(root):
    """Refuse *root* when drawing it goes through more than
    ``MAX_DRAWN_ELEMENTS`` elements, each ``<use>`` counting as all it copies.

    A few ``<use>`` copying each other level by level make a document of a
    few hundred bytes that cairosvg draws until its own limit of 100 000
    copies, some 20 seconds later. This refuses it before drawing anything.
    Each element is counted once, so the count stays linear in the document
    even when the drawing is not.
    """
    by_id = {}
    for element in root.iter():
        if element.get("id"):
            by_id.setdefault(element.get("id"), element)
        link = element.get("href") or element.get(_XLINK_HREF) or ""
        # Drawn by a renderer of its own, outside this count.
        if link.strip().lower().startswith("data:image/svg"):
            raise SvgError("it embeds another SVG document as an image")

    drawn = {}
    on_path = set()
    stack = [(root, False)]
    while stack:
        element, counted_below = stack.pop()
        if counted_below:
            on_path.discard(element)
            target = _referenced(element, by_id)
            total = 1 + sum(drawn[child] for child in element)
            total += drawn[target] if target is not None else 0
            if total > MAX_DRAWN_ELEMENTS:
                raise SvgError(
                    f"drawing it takes more than {MAX_DRAWN_ELEMENTS} elements, "
                    "copies made by <use> included"
                )
            drawn[element] = total
        elif element in on_path:
            raise SvgError("a <use> copies an element that contains it")
        elif element not in drawn:
            on_path.add(element)
            stack.append((element, True))
            stack.extend((child, False) for child in element)
            target = _referenced(element, by_id)
            if target is not None:
                stack.append((target, False))


def rasterize_svg(data, *, max_side=1024):
    """A PNG of *data* on white, its longest side *max_side* pixels.

    The size is fixed here and never read from the document, so a drawing
    declaring itself 100000 pixels wide costs what any other does, and one
    that draws too many elements is refused (``check_drawing_cost``). Nothing
    outside the document is fetched: cairosvg's safe mode reads data URLs only.
    """
    import cairosvg

    root = parse_svg(data)
    check_drawing_cost(root)
    width, height = _proportions(root)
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
