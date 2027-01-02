"""Compile bounds for the regular expressions a mail rule may hold.

``regex.compile`` writes a bounded repeat's contents out once per repetition,
and once more for the loop body when the repeat is open, so ``(?:a{99}){99}){99}``
is a handful of characters that ask the compiler for hundreds of megabytes,
and a wide alternation under a large repeat can overflow its stack and take the
whole process down. The search timeout in ``conditions.py`` only covers the
search, which starts after the compilation, so nothing bounds the compilation
itself.

The engine compiles in two steps: in Python, it builds a syntax tree where a
repeat is one node and optimises it, and its compiler, in C, writes the copies
out. The bounds are measured on that tree, between the two: a rule over them is
refused when it is written and matches nothing when it is already stored. The
tree is the engine's own, private as it is, because a reading written here would
have to follow it everywhere - a comment, a flag, a fuzzy constraint or a class
read differently moves the repeat that follows to another atom, and a costly
pattern passes for a cheap one.
"""

from functools import lru_cache

import regex
from regex._regex_core import (
    GreedyRepeat,
    Info,
    RegexBase,
    Sequence,
    Source,
    String,
    _parse_pattern,
    _UnscopedFlagSet,
)

# 2000 characters is well above a realistic list of addresses in an
# alternation - 30 of them are some 600 characters - and short enough that
# the group count stays bounded: a group costs two characters, and the
# engine's compile time grows with the square of the groups.
MAX_PATTERN_LENGTH = 2000
MAX_PATTERN_EXPANSION = 10_000

# A group called from elsewhere, (?1), is written out again for each way it is
# run: forwards or backwards (a lookbehind), exactly or not (a fuzzy group).
CALL_COPIES = 4


def pattern_within_bounds(pattern: str, flags: int) -> bool:
    """Whether ``pattern`` is short enough and cheap enough to compile with
    ``flags``.

    They are the very flags it is then compiled with: the case ignored, the
    engine makes one class of the branches of ``a|(?i:b)|a|(?i:b)``, and it
    writes each of them out otherwise.
    """
    return len(pattern) <= MAX_PATTERN_LENGTH and _is_affordable(pattern, flags)


# Asked for every message a rule reads: 3.7 ms for a list of 30 addresses, three
# times what the compilation takes, which the engine caches too.
@lru_cache(maxsize=256)
def _is_affordable(pattern: str, flags: int) -> bool:
    """Whether ``pattern`` is cheap enough to compile.

    One the engine cannot read is: its compilation stops at the same place,
    before anything is written out, with an error that says why.
    """
    try:
        return pattern_expansion(pattern, flags) <= MAX_PATTERN_EXPANSION
    except regex.error:
        return True
    except Exception:
        # A nesting too deep to walk, or a bug of the parser: the cost is
        # unknown, and the compiler is not asked to find out.
        return False


def pattern_expansion(pattern: str, flags: int) -> int:
    """The number of nodes ``regex.compile`` writes out for ``pattern``: its
    atoms, and the groups, lookarounds and repeats around them.

    Each repeat multiplies its contents, so nested ones multiply each other,
    which is what makes a few characters expensive. Past the bound, the copies of
    the called groups still to count are left out. Raises ``regex.error`` for what
    is no regular expression.
    """
    tree, info = _syntax_tree(pattern, flags)
    expansion = _expansion(tree)
    for group in {call.group for call, *_ in info.group_calls}:
        if expansion > MAX_PATTERN_EXPANSION:
            # Groups inside one another would each be read to the end.
            break
        # A copy is made from the group as it was parsed: the branches merged in
        # the tree are not in it. Group 0 is the whole pattern.
        copied = info.defined_groups[group][0] if group else tree
        expansion += CALL_COPIES * _expansion(copied)
    return expansion


def _syntax_tree(pattern: str, flags: int) -> tuple[RegexBase, Info]:
    """The tree ``regex.compile`` hands to its compiler for ``pattern``, and what
    it noted along the way: the groups, and the calls made to them."""
    while True:
        source = Source(pattern)
        info = Info(flags, source.char_type)
        info.guess_encoding = regex.UNICODE
        source.ignore_space = bool(info.flags & regex.VERBOSE)
        source.use_unicode_space(bool(info.flags & regex.VERSION1))
        try:
            tree = _parse_pattern(source, info)
            break
        except _UnscopedFlagSet:
            # A flag such as (?V1) holds for the whole pattern, what comes
            # before it included: it is read again from the start.
            flags = info.global_flags
    if not info.flags & (regex.ASCII | regex.LOCALE):
        # Without it, a range is not given the strings its members fold to.
        info.flags |= regex.UNICODE
    reverse = bool(info.flags & regex.REVERSE)
    tree.fix_groups(pattern, reverse, False)
    return tree.optimise(info, reverse), info


def _expansion(node: RegexBase) -> int:
    contents = sum(_expansion(child) for child in _children(node))
    if isinstance(node, String):
        # What a member of a class folds to under (?V1): "ss" for U+00DF.
        contents += len(node.characters)
    if isinstance(node, GreedyRepeat):  # the lazy and possessive ones are too
        loop_body = node.max_count != node.min_count
        # A minimum of zero still writes the contents out once.
        contents *= max(1, node.min_count + loop_body)
    if isinstance(node, Sequence):  # only the order of what it holds
        return max(1, contents)
    # The node itself: 90 groups around one letter are 90 times its cost.
    return 1 + contents


def _children(node: RegexBase):
    """The nodes right under ``node``, whatever attribute its class keeps them in:
    the class a fuzzy constraint tests against sits in a dict."""
    for value in vars(node).values():
        if isinstance(value, dict):
            value = list(value.values())
        for item in value if isinstance(value, list | tuple) else (value,):
            if isinstance(item, RegexBase):
                yield item
