"""Text normalization: substring search, caseless name matching."""

import unicodedata

import regex

# \p{No} is the numbers written as signs ("½", "²"), which \w leaves out.
_WORD = regex.compile(r"[\w\p{No}]+")


def words(text):
    """The words of *text*, in order: what a search cuts a query into."""
    return _WORD.findall(text or "")


class _WithoutAccents(dict):
    """What ``str.translate`` puts in place of each character, worked out the
    first time the character is met: its NFKD form without combining marks."""

    def __missing__(self, code):
        decomposed = unicodedata.normalize("NFKD", chr(code))
        kept = "".join(c for c in decomposed if not unicodedata.combining(c))
        self[code] = kept
        return kept


_WITHOUT_ACCENTS = _WithoutAccents()


def fold_text(text):
    """*text* without accents and case: ``"Hélène"`` and ``"HELENE"`` both give
    ``"helene"``.

    A search stores the folded haystack and folds the needle the same way, so
    a query typed without accents (or on a keyboard that has none) still finds
    the accented name. NFKD also splits compatibility forms (``"ﬁ"`` gives
    ``"fi"``), and ``casefold`` goes further than ``lower`` (``"ß"`` gives
    ``"ss"``), so the result can be longer than the input.
    """
    text = text or ""
    # SQLite calls this for every row a search scans. On ASCII, NFKD and the
    # combining filter change nothing and casefold is lower. Elsewhere, one
    # character at a time gives what normalizing the whole text does: NFKD
    # only reorders combining marks, and none is kept.
    if text.isascii():
        return text.lower()
    return text.translate(_WITHOUT_ACCENTS).casefold()


def caseless(text):
    """*text* folded for Unicode canonical caseless matching.

    Two strings fold alike when they differ only in case or in how their
    accents are encoded (``"É"`` as one code point or as ``"E"`` plus a
    combining accent), which is what a case-insensitive file system that
    ignores normalization takes for one name. Accents still count, unlike
    :func:`fold_text`. The result can be longer than the input.
    """
    decomposed = unicodedata.normalize("NFD", text or "")
    return unicodedata.normalize("NFC", decomposed.casefold())
