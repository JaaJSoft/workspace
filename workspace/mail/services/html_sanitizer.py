"""Clean an email's HTML body down to what the message frame renders.

nh3 builds the page as a browser would, and a few hundred kilobytes written for
it keep it busy for minutes or fill gigabytes, in a call nothing can interrupt.
A body large enough for that is cleaned in a process of its own, which is given
some time and some memory. One that takes more is shown as its text.

This file is also what that process runs, without Django and outside the
package: it imports nothing of the project.
"""

import json
import logging
import math
import subprocess
import sys
import time
from html import escape
from html.parser import HTMLParser
from urllib.parse import unquote

import nh3
import regex

logger = logging.getLogger(__name__)

# What nh3 reads in place, a second at worst: a body's length, and that times
# its tags, since a formatting tag left open is written again in each block that
# follows. The values of its attributes are counted as they are written instead,
# and may add up to IN_PLACE_LENGTH: html5ever's time to write a value holding
# "&" or a character from U+0080 to U+00BF grows with the square of its length.
IN_PLACE_LENGTH = 100_000
IN_PLACE_COST = 30_000_000

SECONDS = 5
MEMORY = 512 * 1024**2
MOST_OUTPUT = 30_000_000
# What reading a body as its text may take on top; what is left then is dropped.
TEXT_SECONDS = 3

_TAGS = {
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "dd",
    "del",
    "div",
    "dl",
    "dt",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "q",
    "s",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}

# class and style stay: the body is rendered in a frame of its own, which the
# app's stylesheets do not reach and out of which no style can draw.
_ATTRIBUTES = {
    "*": {"class", "style", "dir", "lang"},
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height", "title"},
    "td": {"colspan", "rowspan", "align", "valign"},
    "th": {"colspan", "rowspan", "align", "valign"},
    "table": {"border", "cellpadding", "cellspacing", "width"},
}

# Every link leaves the message's frame for a new tab: a target naming the
# frame itself would load the linked page in the middle of the app.
_SET_ATTRIBUTES = {"a": {"target": "_blank"}}

# cid: points at a part of the message itself (RFC 2392). The stored body keeps
# it; services/inline_images resolves it on read.
_URL_SCHEMES = nh3.ALLOWED_URL_SCHEMES | {"cid"}

# What starts a line of its own once a body is reduced to its text.
_BREAKS = frozenset("blockquote br div h1 h2 h3 h4 h5 h6 hr li p pre table tr".split())
# What a body holds that is not its text.
_HIDDEN = frozenset(("script", "style"))
# A decimal reference to no character. Python refuses to read a number of more
# than 4300 digits, and html.parser lets that error through.
_ENDLESS_REFERENCE = regex.compile(r"&#[0-9]{20,};?")


def sanitize_mail_html(html, inline_images=None, *, resolve=False):
    """What the message frame renders of *html*.

    nh3 also gives every link ``rel="noopener noreferrer"``. The pictures the
    body shows are marked in *inline_images*. Its ``cid:`` references are kept
    as they are, or with *resolve* replaced by the address of the part they
    name, and dropped when they name none.
    """
    if not html:
        return ""
    sources = inline_images.sources if resolve else None
    done = None
    if len(html) <= IN_PLACE_LENGTH and len(html) * html.count("<") <= IN_PLACE_COST:
        done = _clean(html, sources, room=IN_PLACE_LENGTH)
    cleaned, shown = done or _clean_apart(html, sources)
    if inline_images is not None:
        inline_images.mark(shown)
    return cleaned


def _clean(html, sources, room=math.inf):
    """*html* cleaned, and the Content-IDs of the pictures it shows.

    None when the values of its attributes take more than *room* characters.
    """
    shown = set()
    written = 0

    def reference(tag, attribute, value):
        nonlocal written
        written += len(value)
        if written > room:
            # Nothing stops nh3 half-way, but without its values it ends at once.
            return None
        if value[:4].lower() != "cid:":
            return value
        content_id = None
        if tag == "img" and attribute == "src":
            content_id = unquote(value[4:]).strip().strip("<>").strip()
            shown.add(content_id)
        return value if sources is None else sources.get(content_id)

    cleaned = nh3.clean(
        html,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        set_tag_attribute_values=_SET_ATTRIBUTES,
        url_schemes=_URL_SCHEMES,
        attribute_filter=reference,
    )
    return None if written > room else (cleaned, shown)


def _clean_apart(html, sources):
    try:
        done = subprocess.run(
            # -I: neither the environment nor this directory decides what the
            # process imports.
            [sys.executable, "-I", __file__],
            input=json.dumps([html, sources]).encode(),
            capture_output=True,
            timeout=SECONDS,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning(
            "A message body of %d characters is shown as text: %s",
            len(html),
            type(exc).__name__,
        )
        return _as_text(html), set()
    cleaned, shown = json.loads(done.stdout)
    return cleaned, set(shown)


class _OutOfTime(Exception):
    pass


class _TextReader(HTMLParser):
    def __init__(self, seconds):
        super().__init__(convert_charrefs=True)
        self.pieces = []
        self._hidden = False
        self._end = time.monotonic() + seconds

    def _check_time(self, *_):
        if time.monotonic() > self._end:
            raise _OutOfTime

    handle_comment = handle_decl = handle_pi = _check_time

    def handle_starttag(self, tag, attrs):
        self._cross(tag, hides=True)

    def handle_endtag(self, tag):
        self._cross(tag, hides=False)

    def _cross(self, tag, hides):
        self._check_time()
        if tag in _HIDDEN:
            self._hidden = hides
        elif tag in _BREAKS:
            self.pieces.append("\n")

    def handle_data(self, data):
        if not self._hidden:
            self.pieces.append(data)


def _as_text(html):
    """The text of *html*, read once from its start to its end."""
    reader = _TextReader(TEXT_SECONDS)
    try:
        reader.feed(_ENDLESS_REFERENCE.sub("\ufffd", html))
        reader.close()
    except _OutOfTime:
        pass
    text = escape("".join(reader.pieces).strip(), quote=False)
    return f'<div style="white-space:pre-line">{text}</div>' if text else ""


def _limit_memory():
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    except ImportError, ValueError, OSError:
        # Windows has no such limit, macOS refuses it.
        pass


def main():
    _limit_memory()
    html, sources = json.load(sys.stdin.buffer)
    cleaned, shown = _clean(html, sources)
    if len(cleaned) > MOST_OUTPUT:
        sys.exit("the cleaned body is too large")
    sys.stdout.write(json.dumps([cleaned, sorted(shown)]))


if __name__ == "__main__":
    main()
