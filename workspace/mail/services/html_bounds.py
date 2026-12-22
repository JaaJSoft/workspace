"""Bring an HTML body to a shape the sanitizer reads in linear time.

nh3 builds the page as a browser would, and a body that leaves its tags open
has it write all of them again at each new one: a few hundred kilobytes keep it
busy for minutes, or come back as hundreds of megabytes, in a call nothing can
interrupt. libxml2 reads the same text once and stops nesting at 256 levels, so
a large body goes through it first. What it writes back is still cleaned by
nh3, never trusted.
"""

import re

from lxml import etree

# How many characters nh3 may write for a body it reads as it came: every tag
# may repeat all that precedes it. It takes a fifth of a second at worst.
PLAIN_COST = 30_000_000
# What a body holds at most, a report of twenty thousand rows: the rest is left
# out. nh3 escapes "&" and the no-break space in a time that grows as the
# square of how many follow each other.
_MOST = {"<": 200_000, "&": 200_000, "\xa0": 200_000}

# A start or end tag, delimited the way the HTML standard does. The first form
# has more than a hundred attributes: both parsers compare each one with the
# others. The second is there to be stepped over, so nothing is read twice.
_NAME = r"</?[a-zA-Z][^\t\n\r\f />]*+"
_ATTRIBUTE = r"""
    [\t\n\r\f /]*+
    [^\t\n\r\f />][^\t\n\r\f /=>]*+
    (?:
        [\t\n\r\f ]*+ = [\t\n\r\f ]*+
        (?: '[^']*+' | "[^"]*+" | (?!['"])[^>\t\n\r\f ]*+ )
    )?+
"""
_TAG = re.compile(
    rf"({_NAME}) (?:{_ATTRIBUTE}){{101,}}+ | {_NAME} (?:{_ATTRIBUTE})*+", re.VERBOSE
)


# The elements the HTML standard opens again in each block when one ends before
# they do (its "formatting" category).
_FORMATTING = frozenset(
    "a b big code em font i nobr s small strike strong tt u".split()
)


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
        cost = inside * (10 + sum(len(name) + len(v) for name, v in element.items()))
        if cost > left:
            element.tag = "span"
        else:
            left -= cost


def bounded_html(html, tags):
    """*html* as it is, or rewritten with *tags* alone when it is large."""
    html = _TAG.sub(lambda tag: tag[1] or tag[0], html)
    for mark, most in _MOST.items():
        html = mark.join(html.split(mark, most)[:most])
    if html.count("<") * len(html) <= PLAIN_COST:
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
    return etree.tostring(root, encoding="unicode", method="html")
