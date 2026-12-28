"""Link preview: URL extraction, OpenGraph metadata fetching, and the
previews a message is given."""

import logging
from urllib.parse import urlparse

import httpx2
import mistune
from trafilatura.metadata import extract_metadata

from workspace.ai.services.web import _HEADERS, _is_url_safe, refuse_blocked_domain
from workspace.common.logging import scrub
from workspace.common.markdown import links
from workspace.common.url_guard import guarded_transport, read_capped
from workspace.core.events import emit

from ..events import LinkPreviewGenerated
from ..models import LinkPreview, MessageLinkPreview
from .rendering import MARKDOWN_PLUGINS

logger = logging.getLogger(__name__)

# The tree of a message as the chat renders it: what is a link there is one here.
_syntax_tree = mistune.create_markdown(renderer=None, plugins=MARKDOWN_PLUGINS)


def extract_urls(text: str, *, max_urls: int = 5) -> list[str]:
    """The HTTP(S) addresses a message links to, each once, in order.

    Returns at most *max_urls*. An address quoted in code is no link.
    """
    if "://" not in text:
        return []
    urls = dict.fromkeys(
        url
        for _, url in links(_syntax_tree(text))
        if url.lower().startswith(("http://", "https://"))
    )
    return list(urls)[:max_urls]


MAX_PAGE_BYTES = 2 * 1024 * 1024


def _fetch_html(url: str) -> str:
    """Fetch a URL and return its HTML content.

    Any member of a conversation picks the URL, so every connection, redirect
    hops included, only goes to a public address off the blocked domains, and
    the body is capped.
    Raises ``ValueError`` for unsafe URLs and oversized pages.
    Raises ``ValueError`` for unsafe URLs, oversized pages or HTTP errors.
    """
    if not _is_url_safe(url):
        raise ValueError("URL points to a private or internal address")

    with (
        httpx2.Client(
            transport=guarded_transport(),
            timeout=10,
            follow_redirects=True,
            headers=_HEADERS,
            max_redirects=3,
            event_hooks={"request": [refuse_blocked_domain]},
        ) as client,
        client.stream("GET", url) as resp,
    ):
        resp.raise_for_status()
        content = read_capped(resp, MAX_PAGE_BYTES)
        encoding = resp.encoding or "utf-8"

    return content.decode(encoding, errors="replace")


def fetch_opengraph(url: str) -> dict[str, str]:
    """Fetch a URL and extract OpenGraph metadata via trafilatura.

    Returns a dict with keys: title, description, image, site_name, favicon.
    Missing keys default to empty string.
    Raises ``ValueError`` for unsafe/private URLs or HTTP errors.
    """
    html = _fetch_html(url)

    doc = extract_metadata(html, default_url=url)

    title = ""
    description = ""
    image = ""
    site_name = ""

    if doc is not None:
        title = doc.title or ""
        description = doc.description or ""
        image = doc.image or ""
        site_name = doc.sitename or ""

    # Favicon fallback: use /favicon.ico at the domain root
    parsed = urlparse(url)
    favicon = f"{parsed.scheme}://{parsed.netloc}/favicon.ico"

    return {
        "title": title,
        "description": description,
        "image": image,
        "site_name": site_name,
        "favicon": favicon,
    }


def _fetch_preview(url: str) -> LinkPreview:
    """Fetch ``url`` and store its preview, or reuse the row a concurrent task stored first."""
    try:
        meta = fetch_opengraph(url)
    except Exception:
        logger.info(
            "fetch_link_previews: failed to fetch %s", scrub(url), exc_info=True
        )
        fields = {"fetch_failed": True}
    else:
        fields = {
            "title": meta.get("title", "")[:500],
            "description": meta.get("description", "")[:2000],
            "image_url": meta.get("image", "")[:2048],
            "favicon_url": meta.get("favicon", "")[:500],
            "site_name": meta.get("site_name", "")[:200],
        }
    preview, _ = LinkPreview.objects.get_or_create(url=url, defaults=fields)
    return preview


def attach_previews(message, urls):
    """Give *message* the preview of each of *urls*, fetched or found again,
    and tell its conversation when it gained one."""
    gained_one = False
    for position, url in enumerate(urls):
        preview = LinkPreview.objects.filter(url=url).first() or _fetch_preview(url)
        if preview.fetch_failed:
            continue  # Don't retry previously failed URLs
        MessageLinkPreview.objects.get_or_create(
            message=message,
            preview=preview,
            defaults={"position": position},
        )
        gained_one = True
    if gained_one:
        emit(LinkPreviewGenerated, message)
