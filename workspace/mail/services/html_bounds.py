"""Bring an HTML body to a shape the sanitizer reads in linear time.

nh3 builds the page as a browser would, and a body that leaves its tags open
has it write all of them again at each new one: a few hundred kilobytes keep it
busy for minutes, or come back as hundreds of megabytes, in a call nothing can
interrupt. libxml2 reads the same text once and stops nesting at 256 levels, so
a large body goes through it first. What it writes back is still cleaned by
nh3, never trusted.
"""

import re
from itertools import islice

from lxml import etree

# How many characters nh3 may write for a body it reads as it came: every tag
# may repeat all that precedes it. It takes a fifth of a second at worst.
PLAIN_COST = 30_000_000
# What a body holds at most, a report of twenty thousand rows: the rest is left
# out.
MOST_TAGS = 200_000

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


def _written(text):
    """How long *text* is at most once nh3 has escaped it."""
    return len(text) + 5 * sum(text.count(mark) for mark in '"&\xa0')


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

    nh3 reads a text or a value again for each character it escapes in it: a
    long text is cut by a tag nh3 drops, which makes two of it. Both parsers
    compare each attribute with the others: a long tag keeps the first ones.
    No "<" is left inside a tag, since a parser that takes what precedes it for
    a comment or a style could start another one there, never looked at here.
    """
    if match[1] is None:
        return match[0] + "<wbr>" if len(match[0]) >= _TEXT else match[0]
    name = "<" + match[1][1:].replace("<", "&lt;")
    attributes = match[0][len(match[1]) :].replace("<", "&lt;")
    if len(attributes) > 300:
        attributes = _tidy(attributes)
    escaped = attributes.count("&") + attributes.count("\xa0")
    if escaped * len(attributes) > 10_000_000:
        return name
    return name + attributes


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
    if html.count("<") * _written(html) <= PLAIN_COST:
        return html
    try:
        root = etree.fromstring(
            html.encode("utf-8", "replace"), etree.HTMLParser(encoding="utf-8")
        )
    except etree.XMLSyntaxError:
        root = None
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
    others = {element.tag for element in root.iter(etree.Element)} - tags
    if others:
        etree.strip_tags(root, *others)
    _tame_formatting(root)
    return _PIECE.sub(_sober, etree.tostring(root, encoding="unicode", method="html"))
