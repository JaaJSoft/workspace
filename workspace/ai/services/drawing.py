"""A drawing a bot writes in SVG, made ready to send as an image.

The source is untrusted: the model may have read a page or a mail that
dictates what it draws. It is never inlined into a page, only shown through
an ``<img>``, where a browser runs no script and loads nothing outside it.
"""

from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from xml.parsers import expat
from xml.sax.saxutils import quoteattr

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

_FENCE = "```"


class DrawingError(ValueError):
    """A drawing that cannot be sent. The message tells the model what to fix."""


@dataclass(frozen=True)
class Drawing:
    svg: bytes
    png: bytes


def _number(value):
    return f"{value:.6g}"


def _unfenced(source):
    """*source* out of the markdown code block a model may wrap it in."""
    text = source.strip()
    if not text.startswith(_FENCE):
        return text
    return text.partition("\n")[2].strip().removesuffix(_FENCE).strip()


class _RootFinder(HTMLParser):
    """Where the first ``<svg>`` start tag is, and how it is written.

    An HTML parser, because an XML one stops at the namespaces a model leaves
    out. It passes over what only quotes a tag: a comment, the prolog.
    """

    def __init__(self):
        super().__init__()
        self.tag = None
        self.position = None

    def handle_starttag(self, tag, attrs):
        written = self.get_starttag_text()
        if self.tag is None and tag == "svg" and written.startswith("<svg"):
            self.tag, self.position = written, self.getpos()


def _root_tag(text):
    """``(tag, end)``: the start tag of the root and where it stops in *text*."""
    finder = _RootFinder()
    finder.feed(text)
    if finder.tag is None:
        raise DrawingError(
            "There is no <svg> element: pass the whole document, from <svg to </svg>."
        )
    if finder.tag.endswith("/>"):
        raise DrawingError("The <svg> element is empty: it draws nothing.")
    line, column = finder.position
    before = sum(len(each) + 1 for each in text.split("\n")[: line - 1])
    return finder.tag, before + column + len(finder.tag)


def _attributes(tag):
    """The attributes of the start tag *tag*, by the name each is written under."""
    found = {}
    parser = expat.ParserCreate()
    parser.StartElementHandler = lambda _name, attributes: found.update(attributes)
    try:
        parser.Parse(f"{tag[:-1]}/>", True)
    except expat.ExpatError as exc:
        raise _unreadable(exc, tag, exc.lineno) from None
    return found


def _start_tag(attributes):
    written = "".join(
        f" {name}={quoteattr(value)}" for name, value in attributes.items()
    )
    return f"<svg{written}>"


def _declare_namespaces(attributes, text):
    """*attributes* with the namespaces models leave out and a browser needs:
    without them an ``<img>`` shows nothing, or the document does not parse."""
    declared = {"xmlns": SVG_NAMESPACE}
    if "xlink:" in text:
        declared["xmlns:xlink"] = "http://www.w3.org/1999/xlink"
    return declared | attributes


def _sized(attributes, box):
    """*attributes* declaring the viewBox *box* and a display size in its
    proportions."""
    width, height = fit_size(box[2], box[3], DISPLAY_SIDE)
    return {
        "viewBox": " ".join(_number(value) for value in box),
        **attributes,
        "width": str(width),
        "height": str(height),
    }


def _unreadable(reason, text, line):
    # A line number means little to a model that wrote the document as one
    # string: the line itself shows it what to fix.
    lines = text.splitlines()
    quoted = ""
    if line and line <= len(lines):
        quoted = f" The line is: {lines[line - 1].strip()[:200]}"
    return DrawingError(
        f"The SVG cannot be read: {reason}.{quoted} Fix it and send the whole "
        "document again."
    )


def _parsed(text):
    try:
        return parse_svg(text.encode())
    except SvgError as exc:
        raise _unreadable(exc, text, exc.line) from None


def prepare_drawing(source):
    """The :class:`Drawing` to send for *source*, the SVG a model wrote.

    It gets the namespaces it left out, a display size and a white backdrop:
    an image cannot follow the light or dark theme around it, so it carries
    the paper it is drawn on. Raises :class:`DrawingError`.
    """
    text = _unfenced(source)
    if len(text) > MAX_SOURCE_CHARS:
        raise DrawingError(
            f"The SVG is {len(text)} characters long, over the {MAX_SOURCE_CHARS} "
            "allowed: draw it with fewer, simpler shapes."
        )

    tag, end = _root_tag(text)
    # The prolog goes, a DOCTYPE being where entities hide, and so does
    # whatever follows the document.
    close = text.rfind("</svg>")
    stop = close + len("</svg>") if close >= end else len(text)
    body = text[end:stop]
    attributes = _declare_namespaces(_attributes(tag), text)

    root = _parsed(_start_tag(attributes) + body)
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
    svg = (_start_tag(_sized(attributes, box)) + backdrop + body).encode()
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
