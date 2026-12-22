"""Bring an HTML body to a shape the sanitizer reads in linear time.

nh3 builds the page as a browser would, and a body that leaves its tags open
has it rebuild all of them at each new one: a few hundred kilobytes keep it
busy for minutes, in a call nothing can interrupt. libxml2 reads the same text
once and stops nesting at 256 levels, so a large body goes through it first.
What it writes back is still cleaned by nh3, never trusted.
"""

import re

from lxml import etree

# Up to this many, nh3 answers within a fifth of a second whatever the shape.
PLAIN_TAGS = 3_000
# What a body holds at most, a report of twenty thousand rows: the rest is left
# out. nh3 escapes "&" and the no-break space in a time that grows as the
# square of how many follow each other.
_MOST = {"<": 200_000, "&": 200_000, "\xa0": 200_000}

# A start or end tag with more than a hundred attributes, read the way the HTML
# standard delimits them. Both parsers compare each attribute with the others.
_CROWDED_TAG = re.compile(
    r"""
    (</?[a-zA-Z][^\t\n\r\f />]*+)
    (?:
        [\t\n\r\f /]*+
        [^\t\n\r\f />][^\t\n\r\f /=>]*+
        (?:
            [\t\n\r\f ]*+ = [\t\n\r\f ]*+
            (?: '[^']*+' | "[^"]*+" | (?!['"])[^>\t\n\r\f ]*+ )
        )?+
    ){101,}+
    """,
    re.VERBOSE,
)


def bounded_html(html, tags):
    """*html* as it is, or rewritten with *tags* alone when it is large."""
    html = _CROWDED_TAG.sub(r"\1", html)
    for mark, most in _MOST.items():
        html = mark.join(html.split(mark, most)[:most])
    if html.count("<") <= PLAIN_TAGS:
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
    return etree.tostring(root, encoding="unicode", method="html")
