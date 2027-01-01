"""Telling a text that says the same thing again.

A model continues what it reads. Shown a few messages of its own that are
alike, it writes another, and each one makes the next more certain, down to a
reply that repeats its own lines until the token cap.
"""

# A shorter line comes back in any text: a greeting, a closing bracket.
_MIN_LINE_CHARS = 20
# Share of a text made of lines already written from which it says nothing new.
_REPEATED_SHARE = 0.4


def _normalized(text):
    return " ".join(text.split()).casefold()


def _lines(text):
    return [line for line in map(_normalized, text.splitlines()) if line]


def says_again(text, said=()):
    """Whether *text* mostly repeats its own lines, or those of the texts *said*."""
    seen = {line for earlier in said for line in _lines(earlier)}
    total = repeated = 0
    for line in _lines(text):
        total += len(line)
        if len(line) < _MIN_LINE_CHARS:
            continue
        if line in seen:
            repeated += len(line)
        seen.add(line)
    return bool(total) and repeated / total >= _REPEATED_SHARE


def is_copy(text, said):
    """Whether *text* is, word for word, one of the texts *said*."""
    wanted = _normalized(text)
    return len(wanted) >= _MIN_LINE_CHARS and any(
        _normalized(earlier) == wanted for earlier in said
    )


def without_loops(text):
    """*text* with each line once when it repeats itself, untouched otherwise."""
    if not says_again(text):
        return text
    seen = set()
    kept = []
    for line in text.splitlines():
        normalized = _normalized(line)
        if normalized and normalized in seen:
            continue
        seen.add(normalized)
        kept.append(line)
    return "\n".join(kept).strip()
