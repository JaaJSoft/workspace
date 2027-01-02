"""Compile bounds for the regular expressions a mail rule may hold.

``regex.compile`` writes a bounded repeat's contents out once per repetition,
and once more for the loop body when the repeat is open, so ``(?:a{99}){99}){99}``
is a handful of characters that ask the compiler for hundreds of megabytes,
and a wide alternation under a large repeat can overflow its stack and take the
whole process down. The search timeout in ``conditions.py`` only covers the
search, which starts after the compilation, so nothing bounds the compilation
itself.

The engine compiles in two steps: its parser, in Python, builds a syntax tree
where a repeat is one node, and its compiler, in C, writes the copies out. The
bounds are measured on that tree, between the two: a rule over them is refused
when it is written and matches nothing when it is already stored. The parser is
the engine's own, private as it is, because one written here would have to
follow it everywhere - a comment, a flag, a fuzzy constraint or a class read
differently moves the repeat that follows to another atom, and a costly pattern
passes for a cheap one.
"""

from functools import lru_cache

import regex
from regex._regex_core import (
    CallGroup,
    Character,
    GreedyRepeat,
    Info,
    RegexBase,
    Sequence,
    Source,
    _parse_pattern,
    _UnscopedFlagSet,
)

# 2000 characters is well above a realistic list of addresses in an
# alternation - 30 of them are some 600 characters - and short enough that
# the group count stays bounded: a group costs two characters, and the
# engine's compile time grows with the square of the groups.
MAX_PATTERN_LENGTH = 2000
MAX_PATTERN_EXPANSION = 10_000

# Under full case folding, the engine turns a class into an alternation of the
# strings its members fold to ("ss" for U+00DF): one per character that folds to
# several, and Unicode has 105 of them. All that matches one character or
# another counts as a class: the engine makes one of a range, and of a property
# next to a character in an alternation.
FULL_CASE_FOLDING = regex.FULLCASE | regex.IGNORECASE
FOLDED_STRINGS = 105

# A group called from elsewhere, (?1), is written out again for each way it is
# run: forwards or backwards (a lookbehind), exactly or not (a fuzzy group).
CALL_COPIES = 4


def pattern_within_bounds(pattern: str) -> bool:
    """Whether ``pattern`` is short enough and cheap enough to compile."""
    return len(pattern) <= MAX_PATTERN_LENGTH and _is_affordable(pattern)


# Asked for every message a rule reads: 2.6 ms for a list of 30 addresses, more
# than the compilation takes, which the engine caches too.
@lru_cache(maxsize=256)
def _is_affordable(pattern: str) -> bool:
    """Whether ``pattern`` is cheap enough to compile.

    One the engine cannot read is: its compilation stops at the same place,
    before anything is written out, with an error that says why.
    """
    try:
        return pattern_expansion(pattern) <= MAX_PATTERN_EXPANSION
    except regex.error:
        return True
    except Exception:
        # A nesting too deep to walk, or a bug of the parser: the cost is
        # unknown, and the compiler is not asked to find out.
        return False


def pattern_expansion(pattern: str) -> int:
    """The number of nodes ``regex.compile`` writes out for ``pattern``: its
    atoms, and the groups, lookarounds and repeats around them.

    Each repeat multiplies its contents, so nested ones multiply each other,
    which is what makes a few characters expensive. Raises ``regex.error`` for
    what is no regular expression.
    """
    tree = _parse(pattern)
    # What a call copies is at most the whole pattern.
    return _expansion(tree) * (1 + CALL_COPIES * _group_calls(tree))


def _parse(pattern: str) -> RegexBase:
    """The engine's syntax tree of ``pattern``, as ``regex.compile`` reads it
    with the case ignored: how a rule runs unless it asks otherwise, and never
    the cheaper of the two."""
    flags = regex.IGNORECASE
    while True:
        source = Source(pattern)
        info = Info(flags, source.char_type)
        info.guess_encoding = regex.UNICODE
        source.ignore_space = bool(info.flags & regex.VERBOSE)
        source.use_unicode_space(bool(info.flags & regex.VERSION1))
        try:
            return _parse_pattern(source, info)
        except _UnscopedFlagSet:
            # A flag such as (?V1) holds for the whole pattern, what comes
            # before it included: it is read again from the start.
            flags = info.global_flags


def _expansion(node: RegexBase) -> int:
    contents = sum(_expansion(child) for child in _children(node))
    folding = getattr(node, "case_flags", None) == FULL_CASE_FOLDING
    if folding and not isinstance(node, Character):
        contents += FOLDED_STRINGS
    if isinstance(node, GreedyRepeat):  # the lazy and possessive ones are too
        loop_body = node.max_count != node.min_count
        # A minimum of zero still writes the contents out once.
        contents *= max(1, node.min_count + loop_body)
    if isinstance(node, Sequence):  # only the order of what it holds
        return max(1, contents)
    # The node itself: 90 groups around one letter are 90 times its cost.
    return 1 + contents


def _group_calls(node: RegexBase) -> int:
    calls = sum(_group_calls(child) for child in _children(node))
    return calls + isinstance(node, CallGroup)


def _children(node: RegexBase):
    """The nodes right under ``node``, whatever attribute its class keeps them in:
    the class a fuzzy constraint tests against sits in a dict."""
    for value in vars(node).values():
        if isinstance(value, dict):
            value = list(value.values())
        for item in value if isinstance(value, list | tuple) else (value,):
            if isinstance(item, RegexBase):
                yield item
