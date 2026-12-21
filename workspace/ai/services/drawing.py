"""A drawing a bot writes in SVG, made ready to send as an image.

The source is untrusted: the model may have read a page or a mail that
dictates what it draws. It is never inlined into a page, only shown through
an ``<img>``, where a browser runs no script and loads nothing outside it.
"""

import re
from dataclasses import dataclass
from io import BytesIO

from workspace.common.svg import (
    SVG_MIME_TYPE,
    SVG_NAMESPACE,
    SvgError,
    fit_size,
    parse_svg,
    plain_length,
    rasterize_svg,
    view_box,
)

# Past a few hundred shapes a drawing is no sketch, and its source is replayed
# with the conversation on every later turn.
MAX_SOURCE_CHARS = 20_000
# Longest side of the size the image declares: an <img> shows a drawing
# written in a 24-unit viewBox at 24 pixels otherwise.
DISPLAY_SIDE = 1024
# How the attachment is described: label, MIME type, category, extension.
DRAWING_MEDIA = ("svg", SVG_MIME_TYPE, "image", ".svg")

# Inline and important: only that outranks a rule of the drawing's own
# stylesheet matching every rect, !important included (rect { fill: none }).
_PAPER = ";".join(
    f"{name}:{value} !important"
    for name, value in (
        ("fill", "#ffffff"),
        ("fill-opacity", "1"),
        ("stroke", "none"),
        ("opacity", "1"),
        ("visibility", "visible"),
        ("display", "inline"),
    )
)

_FENCE = re.compile(r"^```[\w-]*\s*\n(.*?)\n?```$", re.DOTALL)
# The start tag of the root, quoted values holding a ">" included.
_ROOT_TAG = re.compile(r"""<svg\b(?:[^>"']|"[^"]*"|'[^']*')*>""")
_SIZE_ATTRIBUTE = re.compile(r"""\s(?:width|height)\s*=\s*(?:"[^"]*"|'[^']*')""")


class DrawingError(ValueError):
    """A drawing that cannot be sent. The message tells the model what to fix."""


@dataclass(frozen=True)
class Drawing:
    svg: bytes
    png: bytes


def _number(value):
    return f"{value:.6g}"


def _root_tag(text):
    match = _ROOT_TAG.search(text)
    if match is None:
        raise DrawingError(
            "There is no <svg> element: pass the whole document, from <svg to </svg>."
        )
    if match.group().endswith("/>"):
        raise DrawingError("The <svg> element is empty: it draws nothing.")
    return match


def _declare_namespaces(tag, text):
    """*tag* with the namespaces models leave out and a browser needs: without
    them an ``<img>`` shows nothing, or the document does not parse."""
    if not re.search(r"\sxmlns\s*=", tag):
        tag = f'{tag[:4]} xmlns="{SVG_NAMESPACE}"{tag[4:]}'
    if "xlink:" in text and not re.search(r"\sxmlns:xlink\s*=", tag):
        tag = f'{tag[:4]} xmlns:xlink="http://www.w3.org/1999/xlink"{tag[4:]}'
    return tag


def _sized(tag, box):
    """*tag* declaring the viewBox *box* and a display size in its proportions."""
    width, height = fit_size(box[2], box[3], DISPLAY_SIDE)
    tag = _SIZE_ATTRIBUTE.sub("", tag)
    if not re.search(r"\sviewBox\s*=", tag):
        tag = f'{tag[:-1]} viewBox="{" ".join(_number(v) for v in box)}">'
    return f'{tag[:-1]} width="{width}" height="{height}">'


def _parsed(text):
    try:
        return parse_svg(text.encode())
    except SvgError as exc:
        # A line number means little to a model that wrote the document as one
        # string: the line itself shows it what to fix.
        lines = text.splitlines()
        quoted = ""
        if exc.line and exc.line <= len(lines):
            quoted = f" The line is: {lines[exc.line - 1].strip()[:200]}"
        raise DrawingError(
            f"The SVG cannot be read: {exc}.{quoted} Fix it and send the whole "
            "document again."
        ) from None


def prepare_drawing(source):
    """The :class:`Drawing` to send for *source*, the SVG a model wrote.

    It gets the namespaces it left out, a display size and a white backdrop:
    an image cannot follow the light or dark theme around it, so it carries
    the paper it is drawn on. Raises :class:`DrawingError`.
    """
    text = source.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) > MAX_SOURCE_CHARS:
        raise DrawingError(
            f"The SVG is {len(text)} characters long, over the {MAX_SOURCE_CHARS} "
            "allowed: draw it with fewer, simpler shapes."
        )

    match = _root_tag(text)
    # The prolog goes, a DOCTYPE being where entities hide, and so does
    # whatever follows the document.
    close = text.rfind("</svg>")
    stop = close + len("</svg>") if close > match.end() else len(text)
    body = text[match.end() : stop]
    tag = _declare_namespaces(match.group(), text)

    root = _parsed(tag + body)
    box = view_box(root)
    if box is None:
        width = plain_length(root.get("width"))
        height = plain_length(root.get("height"))
        if not (width and height):
            raise DrawingError(
                'Give the <svg> element a viewBox, such as viewBox="0 0 800 600", '
                "that holds every shape."
            )
        box = (0.0, 0.0, width, height)

    backdrop = (
        f'<rect x="{_number(box[0])}" y="{_number(box[1])}" '
        f'width="{_number(box[2])}" height="{_number(box[3])}" style="{_PAPER}"/>'
    )
    svg = (_sized(tag, box) + backdrop + body).encode()
    try:
        png = rasterize_svg(svg)
    except SvgError as exc:
        raise DrawingError(f"The SVG cannot be drawn: {exc}.") from None
    if _is_blank(png):
        raise DrawingError(
            "Nothing shows: every shape falls outside the viewBox, or is drawn "
            "in white on the white background."
        )
    return Drawing(svg=svg, png=png)


def _is_blank(png):
    from PIL import Image

    with Image.open(BytesIO(png)) as image:
        darkest, _ = image.convert("L").getextrema()
    return darkest == 255
