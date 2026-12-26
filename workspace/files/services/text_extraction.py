"""Turn a file's stored blob into plain text.

The one way this application does that. Search reads a file's body through
here, and so does the reader behind the assistant's read_file tool, because
two ways of answering "what words are in this file" is two answers that drift
apart: search finding a word the reader then cannot show is the shape that bug
takes.

A file someone typed is its own text, decoded and nothing more: the parser
guesses an encoding and a format from the content, and takes a short accented
note for Thai. Everything else goes to that one parser, whatever the format.
What is left in this module is policy rather than parsing - which types are
worth looking inside at all, since a photograph and a video hold no words and
reading them would cost a blob apiece for nothing - and the ceilings that bound
the read.

Failure-tolerant by contract: this returns text or None, never raises and
never asks to be retried. A file whose body cannot be read stays findable by
its name.
"""

from __future__ import annotations

import codecs
import logging
from dataclasses import replace

from workspace.common.documents.extraction import (
    DOCUMENT_MIME_TYPES,
    MAX_DOCUMENT_BYTES,
    ExtractedDocument,
    extract_document,
)
from workspace.common.logging import scrub

from ..models import File
from .detection import detect_from_name

logger = logging.getLogger(__name__)

# PostgreSQL rejects a tsvector built from more than ~1 MB of input; this sits
# an order of magnitude below that and bounds the SQLite side too.
BODY_CAP = 100_000

# Types the app files under "text" with a text viewer, so a user reading one on
# screen would not understand why search cannot see the words in front of them.
# JSON and code are read as they are written, which is what someone searching
# them is after: the key and function names.
_TEXT_LIKE_APPLICATION_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-python-code",
    }
)

INDEXABLE_MIME_TYPES = DOCUMENT_MIME_TYPES | _TEXT_LIKE_APPLICATION_TYPES

# What needs the parser: documents, and text whose words have to be told from
# its markup.
_PARSED_MIME_TYPES = DOCUMENT_MIME_TYPES | {
    "text/html",
    "text/xml",
    "application/xml",
    "text/rtf",
}

# Markup whose indentation and blank lines come out of the parser with the
# text, often many times its length.
_MARKUP_MIME_TYPES = frozenset({"text/html", "text/xml", "application/xml"})

# The most a character takes in UTF-8.
_UTF8_CHAR_BYTES = 4


def is_indexable(mime_type):
    """Whether this application looks inside a file of this type."""
    mime = _base_mime(mime_type)
    # Any other text/* subtype is worth reading as-is: better a slightly noisy
    # document than a file nobody can find by its contents.
    return mime in INDEXABLE_MIME_TYPES or mime.startswith("text/")


def file_text(file_obj, *, max_chars):
    """Plain text of *file_obj*'s content: "" when it was read and holds none,
    None when it could not be read."""
    document = _read_document(file_obj, max_chars=max_chars)
    return document.text if document else None


def extract_text(file_obj):
    """The searchable body of a file, bounded to what the index accepts.

    A document's own properties come first: searching an author's name or a
    report's title finds it, and a scan with no text layer is still findable
    by them.
    """
    document = _read_document(file_obj, max_chars=BODY_CAP, drop_layout=True)
    if document is None:
        return None
    parts = (
        document.title,
        document.author,
        document.subject,
        document.keywords,
        document.text,
    )
    return "\n".join(part for part in parts if part)[:BODY_CAP] or None


def _single_spaced(text, *, max_chars):
    """*text* with one space between its words, up to *max_chars*."""
    # Words past the max_chars-th cannot fit, and splitting them out of a
    # large file would cost an object each.
    return " ".join(text.split(maxsplit=max_chars))[:max_chars]


def _read_document(file_obj, *, max_chars, drop_layout=False):
    """*file_obj*'s content as an ExtractedDocument, or None.

    With *drop_layout*, the whitespace that lays markup out does not count
    against *max_chars*.

    The catch is deliberately broad: the parser is pointed at whatever a user
    chose to upload, and every way one of these files can be unreadable -
    encrypted, truncated, a scan with no text layer - has to land on the same
    answer rather than on an exception the caller never planned for.
    """
    if file_obj.node_type != File.NodeType.FILE:
        return None
    mime = _indexable_mime(file_obj)
    if mime is None:
        return None
    if not file_obj.content or not file_obj.content.name or _too_large(file_obj):
        return None
    try:
        with file_obj.content.open("rb") as fh:
            head = b""
            if mime not in _PARSED_MIME_TYPES:
                limit = (max_chars + 1) * _UTF8_CHAR_BYTES
                head = fh.read(limit)
                text = _utf8_text(head, whole=len(head) < limit)
                if text is not None:
                    return ExtractedDocument(
                        text=text[:max_chars], truncated=len(text) > max_chars
                    )
            data = head + fh.read(MAX_DOCUMENT_BYTES - len(head))
        if not data:
            # The parser refuses an empty file, which is read all the same.
            return ExtractedDocument(text="")
        if not (drop_layout and mime in _MARKUP_MIME_TYPES):
            return extract_document(data, max_chars=max_chars)
        # All of the text, which is no longer than its markup: how much of it
        # is layout is only known once it is out.
        document = extract_document(data, max_chars=len(data))
        text = _single_spaced(document.text, max_chars=max_chars)
        return replace(document, text=text)
    except Exception as exc:
        logger.info(
            "No text extracted from file %s: %s", scrub(file_obj.pk), scrub(exc)
        )
        return None


def _utf8_text(head, *, whole):
    """The text a file starts with, *head* being its first bytes. None when
    they are not UTF-8: the parser finds out what they are. The last character
    may be cut, unless they are the *whole* file."""
    if b"\0" in head:
        return None
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(head, final=whole)
    except UnicodeDecodeError:
        return None
    return text.strip()


def _indexable_mime(file_obj):
    """The type *file_obj* is worth reading as, its own or failing that the one
    its name gives, or None.

    mime_type is nullable, and detection falls back to application/octet-stream
    for content it cannot place, so the column alone would leave a file called
    report.docx unread on the strength of a guess that failed.
    """
    for mime_type in (file_obj.mime_type, detect_from_name(file_obj.name).mime_type):
        if is_indexable(mime_type):
            return _base_mime(mime_type)
    return None


def _base_mime(mime_type):
    return (mime_type or "").split(";")[0].strip().lower()


def _too_large(file_obj):
    size = file_obj.size
    if size is None:
        try:
            size = file_obj.content.size
        except OSError, ValueError:
            # Vanished blob or a storage that cannot stat it: the read that
            # follows would fail too.
            return True
    return size > MAX_DOCUMENT_BYTES
