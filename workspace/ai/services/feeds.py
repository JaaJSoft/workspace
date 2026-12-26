"""RSS / Atom / RDF feed parsing for the web tools.

A feed is the cleanest navigation primitive a site offers: a dated list of
what it published, in publication order, without the homepage around it.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

from lxml import etree

from workspace.common.html_text import html_to_text
from workspace.common.logging import scrub

logger = logging.getLogger(__name__)

MAX_ENTRIES = 40
SUMMARY_MAX_CHARS = 220

# Entities are never resolved and the DTD is never loaded: a feed is a
# document from a stranger, and both are how a small one becomes a large one.
_PARSER_OPTIONS = {
    "resolve_entities": False,
    "load_dtd": False,
    "no_network": True,
    "huge_tree": False,
    "recover": True,
}
_PARSER = etree.XMLParser(**_PARSER_OPTIONS)

_RDF_ABOUT = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about"
_ENTRY_TAGS = ("item", "entry")
_ROOT_TAGS = ("rss", "feed", "RDF")
# How far into a document its root element is looked for, and by how much at a
# time: a text that opens no element would be read whole.
_ROOT_WITHIN_BYTES = 64 * 1024
_ROOT_READ_BYTES = 1024
_DATE_TAGS = ("pubDate", "published", "updated", "date", "created")
_SUMMARY_TAGS = ("description", "summary", "subtitle", "content")


@dataclass(frozen=True)
class FeedEntry:
    title: str
    url: str
    date: str
    summary: str


@dataclass(frozen=True)
class Feed:
    title: str
    subtitle: str
    entries: list[FeedEntry]


def looks_like_feed(document: bytes) -> bool:
    """Whether the root element of *document* is a feed's.

    Feeds are routinely served as ``application/xml`` or ``text/xml``, which
    says nothing about what the document is: its root element does. No more is
    read than it takes to reach the end of that element's start tag, which the
    namespaces a feed declares can put far from the first byte.
    """
    parser = etree.XMLPullParser(events=("start",), **_PARSER_OPTIONS)
    for start in range(0, min(len(document), _ROOT_WITHIN_BYTES), _ROOT_READ_BYTES):
        parser.feed(document[start : start + _ROOT_READ_BYTES])
        for _, root in parser.read_events():
            return _localname(root) in _ROOT_TAGS
    return False


def _localname(element) -> str:
    # Not QName, which refuses the "dc:date" of a feed that never declared dc.
    if not isinstance(element.tag, str):
        return ""
    return element.tag.rpartition("}")[2].rpartition(":")[2]


def _children(element, *names: str) -> list:
    return [c for c in element if _localname(c) in names]


def _child_text(element, *names: str) -> str:
    for child in _children(element, *names):
        text = " ".join(child.itertext()).strip()
        if text:
            return text
    return ""


def _plain_text(markup: str, *, max_chars: int) -> str:
    """Reduce a summary - HTML more often than not - to one plain line."""
    text = " ".join(html_to_text(markup).split())
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _normalize_date(raw: str) -> str:
    """Reduce a feed date to ``YYYY-MM-DD``.

    RSS dates are RFC 822 and Atom dates are ISO 8601; a feed that follows
    neither keeps its own string, which still dates the entry for a reader.
    """
    raw = raw.strip()
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except ValueError, TypeError, OverflowError:
        # OverflowError: a year or an offset too large, on the first 3.14 releases.
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError, OverflowError:
        return raw[:40]


def _resolve(base_url: str, link: str) -> str:
    """The absolute address of *link*, empty when it is not a valid one."""
    try:
        return urljoin(base_url, link.strip())
    except ValueError:
        return ""


def _entry_url(entry, base_url: str) -> str:
    """Resolve the page an entry points at, across the three feed dialects."""
    for link in _children(entry, "link"):
        href = (link.get("href") or link.text or "").strip()
        if href and link.get("rel", "alternate") == "alternate":
            if url := _resolve(base_url, href):
                return url
    about = entry.get(_RDF_ABOUT)
    if about and (url := _resolve(base_url, about)):
        return url
    for guid in _children(entry, "guid", "id"):
        value = (guid.text or "").strip()
        if value.startswith(("http://", "https://")):
            if url := _resolve(base_url, value):
                return url
    return ""


def _entry(element, base_url: str) -> FeedEntry:
    return FeedEntry(
        title=_plain_text(_child_text(element, "title"), max_chars=200),
        url=_entry_url(element, base_url),
        date=_normalize_date(_child_text(element, *_DATE_TAGS)),
        summary=_plain_text(
            _child_text(element, *_SUMMARY_TAGS), max_chars=SUMMARY_MAX_CHARS
        ),
    )


def parse_feed(
    content: bytes, base_url: str, *, max_entries: int = MAX_ENTRIES
) -> Feed | None:
    """Parse an RSS, Atom or RDF feed. Returns None when it isn't one.

    Returning None rather than raising is what lets the caller treat a
    mislabelled ``application/xml`` page as the HTML document it really is.
    """
    try:
        root = etree.fromstring(content, parser=_PARSER)
    except etree.XMLSyntaxError as exc:
        logger.debug("Feed parsing failed for %.80s: %s", scrub(base_url), scrub(exc))
        return None
    if root is None or _localname(root) not in _ROOT_TAGS:
        return None

    entries = [
        _entry(element, base_url)
        for element in root.iter()
        if _localname(element) in _ENTRY_TAGS
    ]
    if not entries:
        return None

    # RSS hangs the feed's own title off <channel>, Atom off the root, and
    # both name their entries <title> too - hence the sibling-of-entries scope.
    header = next(iter(_children(root, "channel")), root)
    return Feed(
        title=_plain_text(_child_text(header, "title"), max_chars=200),
        subtitle=_plain_text(
            _child_text(header, "description", "subtitle"), max_chars=SUMMARY_MAX_CHARS
        ),
        entries=entries[:max_entries],
    )
