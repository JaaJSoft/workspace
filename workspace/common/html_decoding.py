"""The text of an HTML document received as bytes."""

import codecs
import email.message

import webencodings
from lxml import etree
from lxml import html as lxml_html

# How far into a document its declaration is looked for. Browsers settle on the
# first 1024 bytes, which a page opening on a long comment or script misses.
_DECLARED_WITHIN_BYTES = 16 * 1024


def _encoding(charset: str) -> webencodings.Encoding | None:
    """What browsers decode *charset* as, or None for one nobody knows.

    A name only Python has ("latin-1") is read as the web's name for it.
    """
    if not charset:
        return None
    if encoding := webencodings.lookup(charset):
        return encoding
    try:
        return webencodings.lookup(codecs.lookup(charset).name)
    except LookupError, ValueError:
        return None


def _charset_parameter(content_type: str) -> str:
    header = email.message.Message()
    header["Content-Type"] = content_type
    return header.get_content_charset("")


def _declared_encoding(document: bytes) -> webencodings.Encoding | None:
    """The encoding the ``<meta>`` tags of *document* name, if any."""
    # Read as Latin-1, which every byte is valid in: the parser would otherwise
    # switch to the charset it meets, and stumble on one it does not know.
    parser = lxml_html.HTMLParser(encoding="iso-8859-1")
    try:
        root = lxml_html.document_fromstring(
            document[:_DECLARED_WITHIN_BYTES], parser=parser
        )
    except etree.ParserError:
        return None
    for meta in root.iter("meta"):
        charset = meta.get("charset", "")
        if not charset and meta.get("http-equiv", "").strip().lower() == "content-type":
            charset = _charset_parameter(meta.get("content", ""))
        if encoding := _encoding(charset):
            # A declaration legible byte by byte is not in UTF-16.
            utf_16 = encoding.name.startswith("utf-16")
            return webencodings.UTF8 if utf_16 else encoding
    return None


def decode_html(document: bytes, header_charset: str | None = None) -> str:
    """Decode *document* the way a browser does.

    A byte order mark wins, then *header_charset*, the one the response headers
    name, then the one the document declares, then UTF-8. The charset is never
    guessed from the text: one stray byte in a UTF-8 page is enough for a guess
    to garble all of it.
    """
    encoding = (
        _encoding(header_charset or "")
        or _declared_encoding(document)
        or webencodings.UTF8
    )
    text, _ = webencodings.decode(document, encoding)
    return text
