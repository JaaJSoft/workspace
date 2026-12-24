"""The README a folder explains itself with, rendered above its listing.

Anyone who can write in the folder writes it, a visitor of a public upload link
included, and it shows inside the app's own pages without being asked for. So
its markup is reduced to plain text formatting: no attribute that could style,
name or bind an element of the page, no picture that would tell another server
who opens the folder.
"""

from __future__ import annotations

import codecs
import logging
from dataclasses import dataclass

import mistune
import nh3

from workspace.common.logging import scrub
from workspace.common.text import caseless

from ..models import File
from .scanning.policy import is_blocked, with_scan

logger = logging.getLogger(__name__)

README_NAME = "README.md"

# What is read of the file. Markdown written to be slow to parse stays under
# half a second at this size.
MAX_BYTES = 64 * 1024

# A formatting tag left open is opened again in every paragraph that follows,
# so a few kilobytes of them build millions of elements. This bounds how many:
# the tags the file writes itself, times the ones of the page it makes.
MAX_REOPENED_TAGS = 300_000

_TAGS = {
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "dd",
    "del",
    "details",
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
    "kbd",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "strong",
    "sub",
    "summary",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}
_ATTRIBUTES = {
    "a": {"href", "title"},
    "abbr": {"title"},
    "ol": {"start"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
}
_URL_SCHEMES = {"http", "https", "mailto"}


class _ReadmeRenderer(mistune.HTMLRenderer):
    def image(self, text, url, title=None):
        return mistune.escape(text)


def _task_list_item(renderer, text, checked=False):
    box = "☑ " if checked else "☐ "
    if text.startswith("<p>"):
        return f"<li><p>{box}{text[3:]}</li>\n"
    return f"<li>{box}{text}</li>\n"


def _markdown(*, escape):
    markdown = mistune.create_markdown(
        renderer=_ReadmeRenderer(escape=escape),
        plugins=["strikethrough", "url", "table", "task_lists"],
    )
    markdown.renderer.register("task_list_item", _task_list_item)
    return markdown


_with_html = _markdown(escape=False)
_html_as_text = _markdown(escape=True)


@dataclass(frozen=True)
class FolderReadme:
    name: str
    html: str
    is_truncated: bool


def find_readme(nodes):
    """The README among *nodes*, what a reader sees of one folder, or None.

    None too when the malware policy denies its content.
    """
    readme = with_scan(
        nodes.filter(node_type=File.NodeType.FILE, name_key=caseless(README_NAME))
    ).first()
    if readme is None or is_blocked(readme):
        return None
    return readme


def readme_version(readme):
    """What tells a page the README it shows is no longer the folder's: empty
    without one."""
    if readme is None:
        return ""
    return f"{readme.pk}:{readme.content_hash or readme.updated_at.isoformat()}"


def render_readme(readme):
    """*readme*, a row of ``find_readme``, as a ``FolderReadme``; None when it
    holds nothing to show."""
    if readme is None:
        return None
    text, is_truncated = _read(readme)
    html = render_markdown(text).strip()
    if not html:
        return None
    return FolderReadme(name=readme.name, html=html, is_truncated=is_truncated)


def render_markdown(text):
    """The Markdown *text* as HTML that is safe to put in a page."""
    html = _with_html(text)
    if text.count("<") * html.count("<") > MAX_REOPENED_TAGS:
        html = _html_as_text(text)
    return nh3.clean(
        html,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        url_schemes=_URL_SCHEMES,
        # A relative address would be read from the page's own.
        url_relative="deny",
        set_tag_attribute_values={"a": {"target": "_blank"}},
    )


def _read(readme):
    """The text of *readme* and whether it was cut at ``MAX_BYTES``."""
    if not readme.content:
        return "", False
    try:
        with readme.content.open("rb") as content:
            data = content.read(MAX_BYTES + 1)
    except OSError as exc:
        logger.warning(
            "README %s cannot be read: %s", scrub(readme.content.name), scrub(exc)
        )
        return "", False
    is_truncated = len(data) > MAX_BYTES
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        # Not final when cut: the last character may be cut in two.
        text = decoder.decode(data[:MAX_BYTES], final=not is_truncated)
    except UnicodeDecodeError:
        return "", False
    return text, is_truncated
