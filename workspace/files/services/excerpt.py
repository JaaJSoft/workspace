"""Extract a short preview (first real content line) from a text file.

Used by the note card popover to show a one-line excerpt under the title.
``first_line_from_text`` is pure (string in, string out); ``first_content_line``
reads the file's stored content (bounded) and delegates to it.
"""

from __future__ import annotations

from workspace.common.html_text import html_to_text
from workspace.common.markdown import syntax_tree, text_of

from .content_reading import read_text_content

# Notes are short; 8 KB is plenty to find the first real line without slurping
# a large blob on every hover.
_EXCERPT_SCAN_MAX_BYTES = 8192

# What holds no line to show: its text is a title, a rule or an address.
_SKIPPED_BLOCKS = frozenset({"heading", "thematic_break", "blank_line"})


def _strip_frontmatter(lines):
    """Drop a leading YAML frontmatter block (``---`` ... ``---``)."""
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return lines[i + 1 :]
        # Unterminated frontmatter: nothing usable after it.
        return []
    return lines


def _lines(tokens):
    """The lines of text a document shows, block after block, titles left out."""
    for token in tokens:
        kind = token["type"]
        if kind in _SKIPPED_BLOCKS:
            continue
        if kind == "block_html":
            yield from html_to_text(token["raw"]).splitlines()
        elif kind == "block_code":
            yield from token["raw"].splitlines()
        elif kind in ("table_head", "table_row"):
            yield " ".join(text_of(cell["children"]) for cell in token["children"])
        elif kind in ("paragraph", "block_text"):
            yield from text_of(token["children"]).splitlines()
        else:
            yield from _lines(token.get("children", ()))


def first_line_from_text(text, max_len=160) -> str:
    """Return the first real content line from markdown/plain text.

    Skips a leading YAML frontmatter block, markdown headings, and blank
    lines, and drops the markup of the line. Returns ``""`` when there is no
    real line. Truncates to ``max_len``.
    """
    if not text:
        return ""
    body = "\n".join(_strip_frontmatter(text.splitlines()))
    lines = (line.strip() for line in _lines(syntax_tree(body)))
    return next(filter(None, lines), "")[:max_len]


def first_content_line(file_obj, max_len=160) -> str:
    """Read ``file_obj``'s text (bounded) and return its first real line.

    Returns ``""`` for folders, empty files, or content that cannot be read
    or decoded as text.
    """
    text = read_text_content(file_obj, max_bytes=_EXCERPT_SCAN_MAX_BYTES)
    if not text:
        return ""
    return first_line_from_text(text, max_len=max_len)
