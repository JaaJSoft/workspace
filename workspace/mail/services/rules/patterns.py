"""Compile bounds for the regular expressions a mail rule may hold.

``regex.compile`` writes a bounded repeat's minimum out once per repetition,
so ``(?:a{99}){99}){99}`` is a handful of characters that ask the compiler
for hundreds of megabytes, and a wide alternation under a large repeat
overflows its stack and takes the whole process down. The search timeout in
``conditions.py`` only covers the search, which starts after the
compilation, so nothing bounds the compilation itself.

The bounds are read off the pattern's text, before anything is compiled: a
rule over them is refused when it is written and matches nothing when it is
already stored. The engine and the patterns people write stay the same -
the bound sits well above anything a mail rule needs, and a repeat whose
minimum is zero (``*``, ``?``, ``{0,m}``) costs nothing and stays allowed.
"""

MAX_PATTERN_LENGTH = 500
MAX_PATTERN_EXPANSION = 10_000


def pattern_expansion(pattern: str) -> int:
    """The number of atoms ``regex.compile`` writes out for ``pattern``.

    A repeat with a minimum writes its contents out that many times; a repeat
    with a minimum of zero stays a single loop node. The result is the
    product of the nested minimums, which is what makes a few characters
    expensive to compile.

    Exact, and cheap, for any pattern up to ``MAX_PATTERN_LENGTH``: the count
    is no wider than the pattern's digit runs allow. Longer patterns are the
    caller's to refuse first - ``pattern_within_bounds`` checks the length.
    """
    frames = []  # the enclosing level's cost, one per open group
    cost = 0
    pending = None  # the last atom's expansion, before its repeat
    quantified = False  # the last token was a quantifier, so a "?" is lazy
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
            cost += pending or 0
            frames.append(cost)
            cost, pending, quantified = 0, None, False
            i += 1
            if pattern[i : i + 2] == "?:":
                i += 2  # "(?:" opens the group; its text is not an atom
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
                # "+" writes one copy out before its loop node; "*" stays one.
                pending = pending + 1 if char == "+" else 1
                quantified = True
            i += 1
            continue
        if char == "?" and not quantified:
            if pending is not None:
                pending = 1  # a minimum of zero stays a single loop node
            i += 1
            continue
        if char == "{":
            repeat = _repeat_at(pattern, i)
            if repeat is not None and pending is not None:
                stop, minimum, maximum = repeat
                if minimum:
                    pending = minimum * pending
                    if maximum is None or maximum > minimum:
                        pending += 1  # the tail past the minimum stays a node
                else:
                    pending = 1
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
    holds.
    """
    return len(pattern) <= MAX_PATTERN_LENGTH and (
        pattern_expansion(pattern) <= MAX_PATTERN_EXPANSION
    )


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
