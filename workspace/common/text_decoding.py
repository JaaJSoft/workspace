"""The text of a plain text file, whichever program wrote it."""

import codecs
from typing import NamedTuple

UTF_8 = "UTF-8"

# UTF-32 comes first: its little-endian mark starts with the one of UTF-16.
_BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF32_LE, "utf-32", "UTF-32"),
    (codecs.BOM_UTF32_BE, "utf-32", "UTF-32"),
    (codecs.BOM_UTF16_LE, "utf-16", "UTF-16"),
    (codecs.BOM_UTF16_BE, "utf-16", "UTF-16"),
)


class DecodedText(NamedTuple):
    text: str
    # What people call the encoding ("Windows-1252"), not a codec's name.
    encoding: str


def decode_text(data: bytes) -> DecodedText | None:
    """The text *data* holds and the encoding it is in, None when it is no
    text this reads.

    A byte order mark settles it, then being valid UTF-8. What is left is read
    as Windows-1252, what browsers fall back to: a guess from the content takes
    a page of French for Czech. It stays an assumption, so a caller must not
    write back a text whose encoding is not ``UTF_8``.
    """
    for mark, codec, encoding in _BYTE_ORDER_MARKS:
        if data.startswith(mark):
            return _decoded(data, codec, encoding)
    decoded = _decoded(data, "utf-8-sig", UTF_8)
    if decoded is None and b"\0" not in data:
        decoded = _decoded(data, "cp1252", "Windows-1252")
    return decoded


def _decoded(data, codec, encoding):
    try:
        return DecodedText(data.decode(codec), encoding)
    except UnicodeDecodeError:
        return None
