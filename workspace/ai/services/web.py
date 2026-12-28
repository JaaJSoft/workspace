"""Web search and page content extraction for AI tools."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx2
import trafilatura
from django.conf import settings
from django.utils.translation import gettext

from workspace.common.documents.extraction import ExtractedDocument
from workspace.common.html_decoding import decode_html
from workspace.common.logging import scrub
from workspace.common.markdown import links as markdown_links
from workspace.common.markdown import syntax_tree
from workspace.common.url_guard import (
    ResponseTooLarge,
    UnsafeUrl,
    check_remote_url,
    guarded_transport,
    read_capped,
)

from .feeds import Feed, looks_like_feed, parse_feed
from .fetch_errors import FetchError, is_transient
from .paging import check_part, part_count
from .pdf import MAX_CHARS, extract_pdf
from .reading import read_for_query

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; WorkspaceBot/1.0; +https://github.com/JaaJSoft/workspace)"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/pdf,"
        "application/rss+xml,application/atom+xml,application/xml;q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.5,fr;q=0.3",
}


def _get_blocked_domains() -> set[str]:
    """Return the set of blocked domains from settings."""
    raw = getattr(settings, "SEARXNG_BLOCKED_DOMAINS", "")
    if not raw:
        return set()
    return {_domain_name(d) for d in raw.split(",") if _domain_name(d)}


def _domain_name(host: str) -> str:
    """*host* as domains are compared: ``evil.com.`` is ``evil.com``, the final
    dot being the DNS root."""
    return host.strip().lower().rstrip(".")


def _is_blocked(host: str) -> bool:
    """Whether *host* is a blocked domain or a subdomain of one."""
    host = _domain_name(host)
    return any(
        host == domain or host.endswith("." + domain)
        for domain in _get_blocked_domains()
    )


def refuse_blocked_domain(request: httpx2.Request) -> None:
    """Request hook of a client that follows redirects: every hop is held to
    the blocked domains, not only the URL that was asked for."""
    if _is_blocked(request.url.host):
        raise UnsafeUrl(
            gettext("'%(host)s' is on a blocked domain.") % {"host": request.url.host}
        )


def _is_url_safe(url: str) -> bool:
    """Return False if *url* is off limits without resolving it - a scheme
    other than http(s), ``localhost``, a non-public IP address - or on a
    blocked domain. A host name's addresses are checked when a fetch connects
    (``guarded_transport``)."""
    try:
        check_remote_url(url)
    except UnsafeUrl:
        return False
    return not _is_blocked(urlparse(url).hostname or "")


SEARCH_TIME_RANGES = ("day", "week", "month", "year")
SEARCH_CATEGORIES = ("general", "news", "science", "it")


def _site_domain(site: str) -> str:
    """Reduce *site* to the bare hostname a ``site:`` operator expects.

    A site is named the way it is read — with a scheme, with a path, or with
    the operator already typed in — and engines match none of those forms.
    """
    site = site.strip().lower().removeprefix("site:").strip()
    if "//" in site:
        site = site.split("//", 1)[1]
    return site.split("/", 1)[0].strip()


def search(
    query: str,
    *,
    max_results: int = 5,
    time_range: str = "",
    category: str = "general",
    site: str = "",
) -> list[dict]:
    """Search the web via SearXNG and return a list of results.

    Each result is a dict with keys: ``title``, ``url``, ``snippet``.
    *time_range* (``day``/``week``/``month``/``year``) and *category*
    (``general``/``news``/``science``/``it``) are ignored unless they name
    something SearXNG knows, so an unsupported filter widens the search rather
    than breaking it. *site* restricts the results to one domain.

    Returns an empty list when SearXNG is not configured, and raises
    :class:`FetchError` when it did not answer: a search that failed says
    nothing about what the web holds.
    """
    base_url = getattr(settings, "SEARXNG_URL", "")
    if not base_url:
        return []

    domain = _site_domain(site)
    if domain:
        query = f"site:{domain} {query}"

    params = {
        "q": query,
        "format": "json",
        "categories": category if category in SEARCH_CATEGORIES else "general",
        "language": "auto",
    }
    if time_range in SEARCH_TIME_RANGES:
        params["time_range"] = time_range

    try:
        with httpx2.Client(timeout=10, follow_redirects=True) as client:
            resp = client.get(
                f"{base_url.rstrip('/')}/search",
                params=params,
                headers={
                    "Accept": "application/json",
                    "User-Agent": _HEADERS["User-Agent"],
                },
            )
            resp.raise_for_status()
            found = resp.json().get("results", [])
    except (httpx2.HTTPError, ValueError) as exc:
        logger.exception("SearXNG search failed for query: %.80s", scrub(query))
        # Without the error's own text, which names the instance's address.
        raise FetchError(
            "The search engine could not be reached or failed, so this says "
            "nothing about what the web holds.",
            transient=is_transient(exc),
        ) from exc

    results = [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", ""),
        }
        for r in found
        if _is_url_safe(r.get("url", ""))
    ][:max_results]
    return results


def search_many(queries: list[str], **kwargs) -> list[dict]:
    """Search several queries at once and merge their results.

    Each query keeps its own *max_results* budget and runs concurrently with
    the others, so a question asked from several angles costs one round of
    latency. A URL several queries return is listed once, under the first of
    them, and every result carries the ``query`` that found it. A lone query
    returns the plain :func:`search` shape.

    A query that failed is left out as long as another one found something.
    Raises its :class:`FetchError` when none did.
    """
    if not queries:
        return []
    if len(queries) == 1:
        return search(queries[0], **kwargs)

    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        searches = [pool.submit(search, query, **kwargs) for query in queries]

    seen: set[str] = set()
    merged = []
    failures: list[FetchError] = []
    for query, batch in zip(queries, searches, strict=True):
        try:
            results = batch.result()
        except FetchError as exc:
            failures.append(exc)
            continue
        for result in results:
            if result["url"] in seen:
                continue
            seen.add(result["url"])
            merged.append({**result, "query": query})
    if failures and not merged:
        raise next((exc for exc in failures if exc.transient), failures[0])
    return merged


MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# A PDF carries its fonts and images along with its text, so the budget that
# fits a whole website's HTML barely fits a ten-page paper.
MAX_PDF_BYTES = 10 * 1024 * 1024

MAX_LINKS = 25
ANCHOR_MAX_CHARS = 80
# Room a part keeps aside for the marker naming the part that follows it. Set
# rather than measured, so a part covers the same characters whatever the
# numbers written into that marker cost, and wide enough that a part carries
# its marker without going over the budget it was asked for.
PART_MARKER_CHARS = 140
# Head of the document the tag-stripping fallback parses. Markup outruns text
# by an order of magnitude, so this still yields far more than any max_chars.
FALLBACK_PARSE_CHARS = 200_000

_FEED_CONTENT_TYPES = ("rss+xml", "atom+xml", "rdf+xml", "feed+json")


def _truncate(text: str, max_chars: int) -> str:
    """Cap *text* at *max_chars*, marker included.

    The marker counts against the budget: the caller asked for a page that
    fits in *max_chars*, and a cap that quietly returns more is not a cap.
    """
    if len(text) <= max_chars:
        return text
    marker = f"\n\n[… truncated at {max_chars} characters — the page continues]"
    return text[: max(max_chars - len(marker), 0)] + marker


def _header(title: str, final_url: str, *fields: str) -> str:
    """Build the block that opens every result.

    The URL is the one the redirects landed on: it is what a citation has to
    name, and the bot is otherwise never told the two differ.
    """
    lines = [f"# {title}"] if title else []
    lines.append(f"Source: {final_url}")
    lines.extend(field for field in fields if field)
    return "\n".join(lines)


def _bare_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _collect_links(markdown: str, final_url: str) -> tuple[list, list]:
    """Split the links of an extracted page into same-site and outbound ones.

    Going deeper into a site and leaving it for another source are different
    decisions, and a bot choosing its next fetch makes them separately.
    """
    base_host = _bare_host(final_url)
    seen = {final_url.split("#", 1)[0]}
    same: list[tuple[str, str]] = []
    external: list[tuple[str, str]] = []

    for anchor, target in markdown_links(syntax_tree(markdown)):
        url = target.split("#", 1)[0]
        # Anchors of one or two characters are pagination and breadcrumb
        # arrows — navigation chrome that survived extraction.
        if (
            not url.startswith(("http://", "https://"))
            or url in seen
            or len(anchor) < 3
        ):
            continue
        seen.add(url)
        if len(anchor) > ANCHOR_MAX_CHARS:
            anchor = anchor[: ANCHOR_MAX_CHARS - 1].rstrip() + "…"
        group = same if _bare_host(url) == base_host else external
        group.append((anchor, url))

    return same, external


def _render_links(same: list, external: list, *, max_links: int = MAX_LINKS) -> str:
    """Render the link list, splitting the cap between the two groups."""
    if not same and not external:
        return ""

    half = max_links // 2
    keep_same = min(len(same), max(half, max_links - len(external)))
    keep_external = min(len(external), max_links - keep_same)
    dropped = (len(same) - keep_same) + (len(external) - keep_external)

    lines = ["## Links"]
    for label, links, keep in (
        ("On this page's site", same, keep_same),
        ("Elsewhere", external, keep_external),
    ):
        if not keep:
            continue
        lines.append(f"{label}:")
        lines.extend(f"- [{anchor}]({url})" for anchor, url in links[:keep])
    if dropped:
        lines.append(f"({dropped} more links not listed)")
    return "\n".join(lines)


def _paged(text: str, max_chars: int, part: int) -> str:
    """Return the *part*-th slice of *text*, ending on how to read the next one.

    The marker is where the reader learns the rest is within reach at all: a
    page cut with nothing said about the cut is a page that ends there.
    """
    if len(text) <= max_chars:
        check_part(part, 1)
        return text

    size = max(max_chars - PART_MARKER_CHARS, 1)
    total = part_count(len(text), size)
    check_part(part, total)

    stretch = text[(part - 1) * size : part * size]
    if part == total:
        return f"{stretch}\n\n[… end of the page — part {part} of {total}]"
    return (
        f"{stretch}\n\n[… part {part} of {total} — read this URL again with "
        f"part={part + 1} for what follows]"
    )


def _one_part(body: str, query: str, max_chars: int, part: int) -> str:
    """Cut *body* down to the one part of it this call returns.

    With a query that is what the stretch of the page the part covers says
    about it; without one, that stretch itself.
    """
    if not body:
        return ""
    if query.strip():
        return read_for_query(body, query, max_chars=max_chars, part=part)
    return _paged(body, max_chars, part)


def _body_budget(header: str, links: str, max_chars: int) -> tuple[int, str]:
    """Room left for the body, and the link list that still fits beside it.

    The body is what was asked for: the link list is dropped whole rather than
    allowed to eat into the page it belongs to. Read before the body is built
    as well as while it is composed, so a body assembled for a question aims
    at the room it will actually get.
    """
    budget = max_chars - len(header) - len(links) - 4
    if budget < max_chars // 2:
        return max_chars - len(header) - 2, ""
    return budget, links


def _compose(header: str, body: str, links: str, max_chars: int) -> str:
    """Assemble header, body and link list within a single *max_chars* budget."""
    body_budget, links = _body_budget(header, links, max_chars)

    body = _truncate(body, max(body_budget, 0)) if body else ""
    return _truncate(
        "\n\n".join(part for part in (header, body, links) if part), max_chars
    )


def _json_or_none(content_type: str, content: bytes) -> str | None:
    """Re-serialize a JSON response compactly, or return None if it isn't JSON.

    HTML extraction yields nothing on a JSON document, and a pretty-printed
    payload spends most of the character budget on indentation.
    """
    if "json" not in content_type:
        return None
    try:
        # Stdlib json: a page off the web may carry a BOM, UTF-16, NaN or a 128-bit integer.
        return json.dumps(
            json.loads(content), ensure_ascii=False, separators=(",", ":")
        )
    except ValueError:
        return None


def _is_pdf(content_type: str, content: bytes) -> bool:
    return "application/pdf" in content_type or content.startswith(b"%PDF-")


def _is_feed(content_type: str, content: bytes) -> bool:
    if any(feed_type in content_type for feed_type in _FEED_CONTENT_TYPES):
        return True
    # Feeds are routinely served as application/xml, text/xml or even
    # text/plain, so the document's own root element is the reliable signal.
    return looks_like_feed(content)


def _render_pdf(
    document: ExtractedDocument,
    final_url: str,
    max_chars: int,
    query: str = "",
    part: int = 1,
) -> str:
    pages = f"Pages: {document.page_count}"
    if document.truncated:
        pages += " (text truncated)"
    header = _header(
        document.title,
        final_url,
        f"Published: {document.date}" if document.date else "",
        pages,
    )
    body = document.text or (
        "This PDF carries no text layer — it is a scan or a set of page "
        "images, and no reader can extract words from it. Look for an HTML "
        "version of the same document instead."
    )
    budget, _ = _body_budget(header, "", max_chars)
    return _compose(header, _one_part(body, query, budget, part), "", max_chars)


def _render_feed(
    feed: Feed, final_url: str, max_chars: int, query: str = "", part: int = 1
) -> str:
    """Render a feed as a dated list — the entries are the point, not prose."""
    header = _header(
        feed.title,
        final_url,
        feed.subtitle,
        f"Entries: {len(feed.entries)}, newest first as the feed ordered them",
    )
    lines = []
    for entry in feed.entries:
        date = f"{entry.date} — " if entry.date else ""
        title = entry.title or entry.url or "(untitled)"
        lines.append(
            f"- {date}[{title}]({entry.url})" if entry.url else f"- {date}{title}"
        )
        if entry.summary:
            lines.append(f"  {entry.summary}")
    budget, _ = _body_budget(header, "", max_chars)
    return _compose(
        header, _one_part("\n".join(lines), query, budget, part), "", max_chars
    )


def _page_metadata(html: str, final_url: str) -> tuple[str, str, str]:
    """Return the title, publication date and author trafilatura can find.

    The date is the field that makes a source datable, and a bot that cannot
    tell a 2019 article from last week's cites both with the same confidence.
    """
    try:
        metadata = trafilatura.extract_metadata(html, default_url=final_url)
    except Exception as exc:
        logger.debug(
            "Metadata extraction failed for %s: %s", scrub(final_url), scrub(exc)
        )
        return "", "", ""
    if metadata is None:
        return "", "", ""
    return (
        (metadata.title or "").strip(),
        (metadata.date or "").strip(),
        (metadata.author or "").strip(),
    )


# Elements whose text a browser never shows.
_UNSHOWN_TAGS = ("script", "style", "template")


def _strip_tags(html: str) -> str:
    """Last-resort extraction: the page's text, tags removed.

    What a browser does not show in the page is left out: scripts, styles,
    templates, and the page's title, which the result's header carries. Only
    the head of the document is parsed: past that point every remaining
    character competes for a budget the visible text has already used up.
    """
    from html.parser import HTMLParser

    class _TextExtractor(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts: list[str] = []
            self.hidden: list[str] = []
            self.titled = False

        def handle_starttag(self, tag, attrs):
            # Only the first title is the page's: the others are those of a
            # drawing, or of the chapters of an XML document.
            page_title = tag == "title" and not self.titled
            if page_title:
                self.titled = True
            if page_title or tag in _UNSHOWN_TAGS:
                self.hidden.append(tag)

        def handle_endtag(self, tag):
            if self.hidden and self.hidden[-1] == tag:
                self.hidden.pop()

        def handle_data(self, data):
            if not self.hidden:
                self.parts.append(data)

    parser = _TextExtractor()
    parser.feed(html[:FALLBACK_PARSE_CHARS])
    return " ".join(parser.parts).strip()


NO_TEXT = "no text content could be extracted from this page"


def _is_plain_text(content_type: str) -> bool:
    """Whether *content_type* is a text whose angle brackets are its own."""
    media_type = content_type.partition(";")[0].strip()
    return media_type.startswith("text/") and not media_type.endswith(("html", "xml"))


def _render_text(
    text: str, final_url: str, max_chars: int, query: str = "", part: int = 1
) -> str:
    """Render a source file, a README or a log as it was written."""
    if not text.strip():
        raise ValueError(NO_TEXT)
    header = _header("", final_url)
    budget, _ = _body_budget(header, "", max_chars)
    return _compose(header, _one_part(text, query, budget, part), "", max_chars)


def _render_html(
    page: str, final_url: str, max_chars: int, query: str = "", part: int = 1
) -> str:
    # Links are kept: they are how a reader moves from this page to the ones
    # it references, and a text-only extraction leaves no way back. The
    # extraction resolves them, against the URL the redirects landed on rather
    # than the one asked for.
    text = trafilatura.extract(
        page,
        include_links=True,
        include_images=False,
        include_tables=True,
        output_format="markdown",
        url=final_url,
    )
    if not text:
        text = _strip_tags(page)
    if not text:
        raise ValueError(NO_TEXT)
    # The link list is gathered before the query narrows the body: it is the
    # page's map, and a reader scoped to one section still navigates the rest.
    links = _render_links(*_collect_links(text, final_url))

    title, date, author = _page_metadata(page, final_url)
    header = _header(
        title,
        final_url,
        f"Published: {date}" if date else "",
        f"By: {author}" if author else "",
    )
    budget, _ = _body_budget(header, links, max_chars)
    return _compose(header, _one_part(text, query, budget, part), links, max_chars)


def fetch_and_extract(
    url: str, *, max_chars: int = 12000, query: str = "", part: int = 1
) -> str:
    """Fetch a URL and extract its content as link-preserving markdown.

    Five kinds of document are read: HTML through *trafilatura* (editorial
    content, navigation and ads stripped, hyperlinks kept so a follow-up fetch
    can navigate), PDF through *Tika*, RSS/Atom feeds as a dated entry list,
    JSON as compact JSON, and any other text as it was written. Everything but
    JSON opens with a header naming the final URL, along with the title and
    date a document has, and HTML closes with its links gathered into a list.

    A *query* narrows what comes back: a page too long for the budget is
    reduced to the passages of it that answer the query, plus the outline of
    its sections — JSON excepted, a compact payload having no passages to
    choose between.

    A document still too long for one result comes back cut into parts, each
    of them naming the part that follows it; *part* asks for that one. The
    budget is then per call rather than per page, and no stretch of a document
    is out of reach.

    Raises ``ValueError`` for unsafe URLs, fetch failures, a page that holds no
    text, and a *part* the document does not have; a fetch failure is a
    :class:`FetchError`, which says whether fetching again may succeed.
    """
    if not _is_url_safe(url):
        raise ValueError("URL points to a private or internal address")

    # Every connection, redirect hops included, goes through the guard, which
    # raises UnsafeUrl (a ValueError) for a name resolving to an internal
    # address, and through the hook, which raises it for a blocked domain. The
    # body is read up to the larger of the two caps, the PDF one.
    try:
        with (
            httpx2.Client(
                transport=guarded_transport(),
                timeout=15,
                follow_redirects=True,
                headers=_HEADERS,
                max_redirects=5,
                event_hooks={"request": [refuse_blocked_domain]},
            ) as client,
            client.stream("GET", url) as resp,
        ):
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "").lower()
            try:
                content = read_capped(resp, MAX_PDF_BYTES)
            except ResponseTooLarge:
                raise ValueError(_too_large(content_type)) from None
            encoding = resp.encoding or "utf-8"
            header_charset = resp.charset_encoding
            final_url = str(resp.url)
    except httpx2.HTTPError as exc:
        raise FetchError(
            f"Failed to fetch URL: {exc}", transient=is_transient(exc)
        ) from exc

    if _is_pdf(content_type, content):
        return _render_pdf(
            extract_pdf(content, max_chars=MAX_CHARS), final_url, max_chars, query, part
        )

    if len(content) > MAX_RESPONSE_BYTES:
        raise ValueError(_too_large(content_type))

    payload = _json_or_none(content_type, content)
    if payload is not None:
        return _paged(payload, max_chars, part)

    if _is_feed(content_type, content):
        feed = parse_feed(content, final_url)
        if feed is not None:
            return _render_feed(feed, final_url, max_chars, query, part)

    if _is_plain_text(content_type):
        text = content.decode(encoding, errors="replace")
        return _render_text(text, final_url, max_chars, query, part)

    page = decode_html(content, header_charset)
    return _render_html(page, final_url, max_chars, query, part)


def _too_large(content_type: str) -> str:
    if "application/pdf" in content_type:
        return f"PDF too large (>{MAX_PDF_BYTES // (1024 * 1024)} MB)"
    return f"Response too large (>{MAX_RESPONSE_BYTES // (1024 * 1024)} MB)"
