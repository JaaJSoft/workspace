"""Bring an HTML body to a shape the sanitizer reads in linear time.

nh3 builds the page as a browser would, and a body that leaves its tags open
has it write all of them again at each new one: a few hundred kilobytes keep it
busy for minutes, or come back as hundreds of megabytes, in a call nothing can
interrupt. libxml2 reads the same text once, so a large body goes through it
first. What it writes back is still cleaned by nh3, never trusted.

libxml2 gives up on a body nested 256 levels deep, a long exchange of replies,
and keeps only what came before. Such a body is read again with fewer levels.
"""

import re
from collections import Counter
from itertools import islice

from lxml import etree

# How many characters nh3 may write for a body it reads as it came: every tag
# may repeat all that precedes it. It takes a fifth of a second at worst.
PLAIN_COST = 30_000_000
# The same for a text, which nh3 reads again at each character it escapes in it.
PLAIN_TEXT_COST = 10_000_000_000
# What a body holds at most, a report of twenty thousand rows: the rest is left
# out.
MOST_TAGS = 200_000
# What libxml2 reads of a body without being told to go on: bytes, and levels.
_LIBXML2_SIZE = 10_000_000
_LIBXML2_DEPTH = 256

# The HTML standard's own way to tell a tag, its attributes and the text apart.
_ATTRIBUTE = r"""
    [\t\n\r\f /]*+
    ([^\t\n\r\f />][^\t\n\r\f /=>]*+)
    (?:
        [\t\n\r\f ]*+ = [\t\n\r\f ]*+
        (?: '([^']*+)' | "([^"]*+)" | (?!['"])([^>\t\n\r\f ]*+) )
    )?+
"""
_ATTRIBUTES = re.compile(_ATTRIBUTE, re.VERBOSE)
_ATTRIBUTE_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:.-]*")
MOST_ATTRIBUTES = 40
# A tag, or a stretch of text that does not end in the middle of an entity.
_TEXT = 4000
_PIECE = re.compile(
    rf"""
    (</?[a-zA-Z][^\t\n\r\f />]*+) (?:{_ATTRIBUTE})*+
    | [^<]{{1,{_TEXT}}}+ [^<&;\xa0\t\n\r\f ]*+ ;?+
    """,
    re.VERBOSE,
)

# The elements the HTML standard opens again in each block when one ends before
# they do (its "formatting" category).
_FORMATTING = frozenset(
    "a b big code em font i nobr s small strike strong tt u".split()
)
_VOID = frozenset("area base br col embed hr img input link meta param".split())
# Void as well, but libxml2 puts what follows inside them.
_VOID_TO_NH3 = frozenset("source track wbr".split())
# How deep the elements that wrap each reply of an exchange go in one another,
# and the others below them.
_DEEPEST_WRAPPER = 200
_DEEPEST = 240


def _escaped(text):
    return sum(text.count(mark) for mark in '"&\xa0')


def _written(text):
    """How long *text* is at most once nh3 has escaped it."""
    return len(text) + 5 * _escaped(text)


def _tidy(attributes):
    """The first *attributes*, written so that both parsers read the same ones."""
    tidy = []
    for found in islice(_ATTRIBUTES.finditer(attributes), MOST_ATTRIBUTES):
        name, *values = found.groups("")
        if _ATTRIBUTE_NAME.fullmatch(name):
            value = "".join(values).replace('"', "&quot;")
            tidy.append(f' {name}="{value}"')
    return "".join(tidy)


def _sober(match):
    """A piece of the body, without what would make it cost more than its size.

    Both parsers compare each attribute with the others: a long tag keeps the
    first ones. nh3 reads a value again for each character it escapes in it.
    No "<" is left inside a tag, since a parser that takes what precedes it for
    a comment or a style could start another one there, never looked at here.
    """
    if match[1] is None:
        return match[0]
    name = "<" + match[1][1:].replace("<", "&lt;")
    attributes = match[0][len(match[1]) :].replace("<", "&lt;")
    if len(attributes) > 300:
        attributes = _tidy(attributes)
    escaped = attributes.count("&") + attributes.count("\xa0")
    if escaped * len(attributes) > 10_000_000:
        return name
    return name + attributes


def _parted(match):
    """The same, a long text cut by a tag that shows nothing: it makes two of it.

    Not in a body nh3 reads as it came: it would show in a ``<textarea>`` or a
    ``<title>``, whose tags are text to it and not to libxml2.
    """
    if match[1] is None and len(match[0]) >= _TEXT:
        return match[0] + "<param>"
    return _sober(match)


def _shallow(html):
    """*html* with its deepest elements next to one another, not nested.

    An element past the limit closes the one it is in first. Each end tag also
    closes what was left open inside its element, so that no parser finds the
    body deeper than counted here.
    """
    opened, closed_early = [], Counter()

    def flatten(match):
        tag = match[1]
        name = tag and tag.strip("</").lower()
        if not name or name in _VOID:
            return match[0]
        if name in _VOID_TO_NH3:
            return "<param"
        if tag[1] != "/":
            before = ""
            wraps = name in ("div", "blockquote")
            if len(opened) >= (_DEEPEST_WRAPPER if wraps else _DEEPEST):
                closed_early[opened[-1]] += 1
                before = f"</{opened.pop()}>"
            opened.append(name)
            return before + match[0]
        if closed_early[name]:
            closed_early[name] -= 1
        elif name in opened:
            inside = []
            while opened[-1] != name:
                inside.append(f"</{opened.pop()}>")
            opened.pop()
            return "".join(inside) + f"</{name}"
        return "<param"

    return _PIECE.sub(flatten, html)


def _read(body, huge=False):
    """The page libxml2 makes of *body*, or None when it is empty."""
    parser = etree.HTMLParser(encoding="utf-8", huge_tree=huge)
    try:
        return etree.fromstring(body, parser)
    except etree.XMLSyntaxError:
        return None


def _is_whole(page, body):
    """Whether libxml2 read *body* to its end.

    Its error log does not tell: it is full after a hundred unknown tags. A
    page it gave up on ends on the element that was too deep.
    """
    last, levels = page, 1
    while len(last):
        last, levels = last[-1], levels + 1
    return levels < _LIBXML2_DEPTH and len(body) < _LIBXML2_SIZE


def _tame_formatting(root):
    """Turns into spans the formatting elements that would be copied too much."""
    seen, opened, left = 0, [], PLAIN_COST
    for event, element in etree.iterwalk(root, events=("start", "end")):
        if event == "start":
            seen += 1
            opened.append(seen)
            continue
        inside = seen - opened.pop()
        if element.tag not in _FORMATTING:
            continue
        cost = inside * (
            10 + sum(len(name) + _written(value) for name, value in element.items())
        )
        if cost > left:
            element.tag = "span"
        else:
            left -= cost


def bounded_html(html, tags):
    """*html* nearly as it is, or rewritten with *tags* alone when it is large."""
    html = "<".join(html.split("<", MOST_TAGS)[:MOST_TAGS])
    html = _PIECE.sub(_sober, html)
    if (
        html.count("<") * _written(html) <= PLAIN_COST
        and _escaped(html) * len(html) <= PLAIN_TEXT_COST
    ):
        return html
    html = _PIECE.sub(_parted, html)
    body = html.encode("utf-8", "replace")
    root = _read(body)
    if root is not None and not _is_whole(root, body):
        root = _read(_shallow(html).encode("utf-8", "replace"), huge=True)
    if root is None:
        return ""
    etree.strip_elements(
        root,
        etree.Comment,
        etree.ProcessingInstruction,
        "script",
        "style",
        with_tail=False,
    )
    # Under one name: each element is compared with every name to strip.
    for element in root.iter(etree.Element):
        if element.tag not in tags:
            element.tag = "other"
    etree.strip_tags(root, "other")
    _tame_formatting(root)
    return _PIECE.sub(_parted, etree.tostring(root, encoding="unicode", method="html"))
