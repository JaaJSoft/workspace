"""Compile bounds for the regular expressions a mail rule may hold.

``regex.compile`` writes a bounded repeat's contents out once per repetition,
and once more for the loop body when the repeat is open, so ``(?:a{99}){99}){99}``
is a handful of characters that ask the compiler for hundreds of megabytes,
and a wide alternation under a large repeat overflows its stack and takes the
whole process down. The search timeout in ``conditions.py`` only covers the
search, which starts after the compilation, so nothing bounds the compilation
itself.

The bounds are read off the pattern's text, before anything is compiled: a
rule over them is refused when it is written and matches nothing when it is
already stored. The engine and the patterns people write stay the same - the
bound sits well above anything a mail rule needs, and a repeat whose minimum
is zero (``*``, ``?``, ``{0,m}``) writes its contents out once and stays
allowed when they fit.
"""

# 2000 characters is well above a realistic list of addresses in an
# alternation - 30 of them are some 600 characters - and short enough that
# the group count stays bounded: a group costs two characters, and the
# engine's compile time grows with the square of the groups.
MAX_PATTERN_LENGTH = 2000
MAX_PATTERN_EXPANSION = 10_000


def pattern_expansion(pattern: str) -> int:
    """The number of atoms ``regex.compile`` writes out for ``pattern``.

    A repeat writes its contents out its minimum times, and once more for the
    loop body when the repeat is open (``+``, ``{n,}``, ``{n,m}`` with a
    maximum above the minimum); a repeat whose minimum is zero writes its
    contents out once. The result is the product of the nested minimums,
    which is what makes a few characters expensive to compile.

    What the engine reads and moves past without a body - a ``(?#...)``
    comment, a plain ``(?i)`` flag group - leaves the repeat that follows
    attached to the atom before it, as the engine attaches it. Verbose mode
    is not read at all: the engine then ignores whitespace and comments even
    inside the braces, so the counts are not the ones the text shows, and a
    verbose pattern scores over the bound.

    Exact, and cheap, for any pattern up to ``MAX_PATTERN_LENGTH``: the count
    is no wider than the pattern's digit runs allow. Longer patterns are the
    caller's to refuse first - ``pattern_within_bounds`` checks the length.
    """
    frames = []  # the enclosing level's cost, one per open group
    cost = 0
    pending = None  # the last atom's expansion, before its repeat
    quantified = False  # the last token was a quantifier, so a next one is a modifier
    i = 0
    end = len(pattern)
    while i < end:
        char = pattern[i]
        if char == "\\":
            # An escaped character is one atom; a trailing backslash is the
            # engine's to refuse.
            i += 2
            cost += pending or 0
            pending, quantified = 1, False
            continue
        if char == "[":
            # A character class is one atom; its braces and parens are text.
            i += 1
            if i < end and pattern[i] == "^":
                i += 1
            if i < end and pattern[i] == "]":
                i += 1  # a ] right after [ or [^ is a literal member
            while i < end and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1  # past the closing ], or past the end: unclosed, refused
            cost += pending or 0
            pending, quantified = 1, False
            continue
        if char == "(":
            intro = _group_intro(pattern, i)
            if intro is None:
                # A plain group: everything up to its ")" is a body.
                cost += pending or 0
                frames.append(cost)
                cost, pending, quantified = 0, None, False
                i += 1
                continue
            stop, body = intro
            if body == "verbose":
                # The engine ignores whitespace and comments even inside the
                # braces: the counts are not the ones the text shows.
                return MAX_PATTERN_EXPANSION + 1
            i = stop
            if body:
                cost += pending or 0
                frames.append(cost)
                cost, pending, quantified = 0, None, False
            # A skipped introducer carries no body: the repeat that follows
            # still belongs to the atom before it, as the engine reads it.
            continue
        if char == ")":
            if frames:
                group = cost + (pending or 0)
                cost, pending = frames.pop(), group
            else:
                pending = 0  # unbalanced: the engine refuses the pattern
            quantified = False
            i += 1
            continue
        if char in "*+" and not quantified:
            if pending is not None:
                if char == "+":
                    # One copy at the minimum, one for the loop body.
                    pending = 2 * pending
                # "*" keeps the contents: a minimum of zero writes them once.
                quantified = True
            i += 1
            continue
        if char == "?" and not quantified:
            # A minimum of zero writes the contents once, as "*".
            quantified = True
            i += 1
            continue
        if char == "{":
            repeat = _repeat_at(pattern, i)
            if repeat is not None and pending is not None:
                stop, minimum, maximum = repeat
                if minimum:
                    if maximum is None or maximum > minimum:
                        pending = (minimum + 1) * pending  # copies + loop body
                    else:
                        pending = minimum * pending
                # else: a minimum of zero writes the contents once.
                quantified = True
                i = stop
                continue
            # Not a repeat, or nothing to repeat: a literal brace, which the
            # engine also reads as one when the shape does not close.
            cost += pending or 0
            pending, quantified = 1, False
            i += 1
            continue
        cost += pending or 0
        pending, quantified = 1, False
        i += 1
    cost += pending or 0
    while frames:
        cost += frames.pop()
    return cost


def pattern_within_bounds(pattern: str) -> bool:
    """Whether ``pattern`` is short enough and cheap enough to compile.

    The length goes first: the expansion is only as cheap to read as the
    pattern is short, and a pattern past the length is refused whatever it
    holds. A verbose pattern scores over the bound, its counts unreadable.
    """
    return len(pattern) <= MAX_PATTERN_LENGTH and (
        pattern_expansion(pattern) <= MAX_PATTERN_EXPANSION
    )


def _group_intro(pattern: str, start: int) -> tuple[int, bool | str] | None:
    """What ``pattern[start:]`` opens as a group: the ``(index past the
    introducer, body)``, or ``None`` when it is a plain ``(``.

    ``body`` is ``False`` for what the engine reads and moves past without a
    body - a ``(?#...)`` comment or a plain ``(?i)`` flag group - ``True``
    for what opens a body the scanner must read, and ``"verbose"`` for a flag
    group that turns verbose mode on.
    """
    end = len(pattern)
    if pattern[start + 1 : start + 2] != "?":
        return None
    i = start + 2
    if pattern[i : i + 1] == "#":
        # A comment: the engine skips to its closing paren, whatever it holds.
        close = pattern.find(")", i + 1)
        return (end if close < 0 else close + 1, False)
    if pattern[i : i + 1] == ":":
        return (i + 1, True)  # "(?:"
    j = i
    while j < end and (
        pattern[j] == "-" or pattern[j].isascii() and pattern[j].isalpha()
    ):
        j += 1
    if j > i and j < end and pattern[j] in ":)":
        if "x" in pattern[i:j]:
            return (j + 1, "verbose")
        # A plain flag group carries no body; "(?i:...)" opens one.
        return (j + 1, pattern[j] == ":")
    if pattern[i : i + 2] == "P<":
        close = pattern.find(">", i)
        return (end if close < 0 else close + 1, True)  # "(?P<name>"
    if pattern[i : i + 1] in ("=", "!"):
        return (i + 1, True)  # "(?=", "(?!"
    if pattern[i : i + 2] in ("<=", "!<"):
        return (i + 2, True)  # "(?<=", "(?<!"
    return None


def _repeat_at(pattern: str, start: int) -> tuple[int, int, int | None] | None:
    """If ``pattern[start:]`` opens a ``{n}``, ``{n,}`` or ``{n,m}`` repeat,
    its ``(index past it, minimum, maximum)``, the maximum ``None`` when the
    repeat is open. A count left empty reads as zero (``{,m}``)."""
    i = start + 1
    end = len(pattern)
    low = 0
    digits = False
    while i < end and pattern[i].isascii() and pattern[i].isdigit():
        low = low * 10 + (ord(pattern[i]) - 48)
        digits = True
        i += 1
    maximum = None
    if i < end and pattern[i] == ",":
        i += 1
        high = 0
        high_digits = False
        while i < end and pattern[i].isascii() and pattern[i].isdigit():
            high = high * 10 + (ord(pattern[i]) - 48)
            high_digits = True
            digits = True
            i += 1
        if high_digits:
            maximum = high  # else "{n,}": the repeat is open
    else:
        maximum = low  # "{n}" is exact
    # "{}" and "{,}" hold no count: the engine reads them as literal braces.
    if not digits or i >= end or pattern[i] != "}":
        return None
    return i + 1, low, maximum
