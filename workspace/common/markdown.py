"""Reading markdown: its links, its headings, its text.

Everything is read off mistune's syntax tree, so a link is what a renderer
makes a link of: one quoted in code is not, and an address holding parentheses
is read whole. ``balanced_url`` goes in the plugins of a parser or a renderer
in place of mistune's ``url``.
"""

from urllib.parse import unquote, urlsplit

import mistune
from mistune.plugins.url import URL_LINK_PATTERN
from mistune.util import escape_url, unescape

_LINE_BREAKS = frozenset({"linebreak", "softbreak"})
# What ends the sentence or the emphasis around a bare address, not the address
# (GitHub's rule).
_AFTER_AN_ADDRESS = "?!.,:*_~)"


def _parse_balanced_url(inline, match, state):
    start = match.start()
    address = match.group()
    if state.brackets:
        address = address.partition("]")[0]
    address = address.rstrip(_AFTER_AN_ADDRESS)
    if not address.partition("://")[2]:
        return None
    end = start + len(address)
    # A closing parenthesis belongs to an address that opened it:
    # https://x.org/Python_(language), and not (see https://x.org/a).
    opened = address.count("(") - address.count(")")
    while opened > 0 and state.src.startswith(")", end):
        opened -= 1
        end += 1
    address = state.src[start:end]
    if state.in_link or state.depth >= inline.max_nested_level:
        inline.process_text(address, state)
        return end
    state.append_token(
        {
            "type": "link",
            "children": [{"type": "text", "raw": address}],
            "attrs": {"url": escape_url(address)},
            "_autolink": address,
        }
    )
    return end


def balanced_url(md):
    """The mistune plugin that links bare addresses, their parentheses kept."""
    md.inline.register("url_link", URL_LINK_PATTERN, _parse_balanced_url)


# The syntax tree of a document, bare addresses left as text.
syntax_tree = mistune.create_markdown(
    renderer=None, plugins=["strikethrough", "table", "task_lists"]
)


def walk(tokens):
    """Every token of a tree, in reading order, each before what it holds."""
    # A stack rather than recursion: mistune bounds the nesting of a document,
    # not to a depth this code should have to know.
    pending = [iter(tokens)]
    while pending:
        token = next(pending[-1], None)
        if token is None:
            pending.pop()
            continue
        yield token
        if children := token.get("children"):
            pending.append(iter(children))


def text_of(tokens):
    """The text *tokens* show, markup gone: an image counts as its alternative
    text, a line break as a newline, raw HTML as nothing."""
    parts = []
    for token in walk(tokens):
        kind = token["type"]
        if kind in _LINE_BREAKS:
            parts.append("\n")
        elif kind == "text":
            parts.append(unescape(token["raw"]))
        elif kind != "inline_html" and "children" not in token:
            parts.append(token.get("raw", ""))
    return "".join(parts)


def _one_line(tokens):
    return " ".join(text_of(tokens).split())


def _readable_host(url):
    """*url* with the host mistune percent-encoded written out again: a browser
    reads ``%C3%A9.com``, no other client does."""
    try:
        parts = urlsplit(url)
        host = unquote(parts.hostname or "")
        if host.isascii():
            return url
        user, at, address = parts.netloc.rpartition("@")
        name, colon, port = address.partition(":")
        netloc = user + at + unquote(name) + colon + port
        readable = parts._replace(netloc=netloc).geturl()
        # A separator the host encoded would, written out, name another host.
        return readable if urlsplit(readable).hostname == host.lower() else url
    except ValueError:
        return url


def links(tokens):
    """``(text, address)`` of each link of a tree, in reading order."""
    for token in walk(tokens):
        if token["type"] == "link":
            yield _one_line(token["children"]), _readable_host(token["attrs"]["url"])


def headings(tokens):
    """``(level, text)`` of each heading of a document, in order.

    Those of the document itself: a quote's or a list item's is not a section
    of it.
    """
    for token in tokens:
        if token["type"] == "heading":
            yield token["attrs"]["level"], _one_line(token["children"])


def inline_text(markdown):
    """One line of text out of *markdown*, a fragment holding no block."""
    return _one_line(syntax_tree.inline(markdown, {}))
