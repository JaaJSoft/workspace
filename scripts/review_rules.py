#!/usr/bin/env python3
# /// script
# requires-python = ">=3.14"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Turn the project's guidelines into the rules of the automatic code review.

``CLAUDE.md`` and ``.claude/rules/`` are the only place the conventions are
written. OpenCodeReview reads neither: it takes a JSON file of ``{path, rule}``
entries, where the first path that matches wins. This writes that file for the
files of one pull request, whose paths come on the standard input:

    git diff --name-only main... | python scripts/review_rules.py > rules.json

There is one entry per file extension (per name for a file without one) and not
one per file. The reviewer reads up to ten files at once and repeats the rules
of each distinct entry, so entries that differ from one file to the next would
fill its context with copies of the same text.
"""

import json
import re
import sys
from pathlib import Path, PurePosixPath

import yaml

ROOT = Path(__file__).resolve().parent.parent
GUIDELINES = ROOT / "CLAUDE.md"
RULES = ROOT / ".claude" / "rules"

BRACES = re.compile(r"\{([^{}]*)\}")

# How an agent works on the repository, which says nothing of the code.
NOT_ABOUT_THE_CODE = frozenset(
    {
        "Commands",
        "Workflow",
        "Git",
        "Issues",
        "PR Descriptions",
        "Opening and Following a PR",
    }
)

# The reviewer skips the tests unless told otherwise, and then reports every fix
# as shipped without one.
TESTS = ["**/tests/**/*.{py,js}"]

# What the reviewer is shown. It leaves out the rest without a word: a compiled
# catalog, an image, a document, a lockfile.
SHOWN = frozenset(
    {".css", ".html", ".js", ".json", ".po", ".py", ".toml", ".yaml", ".yml"}
)

UNSEEN = """\
These files are changed too, although you may not be shown them. Never report
one of them as missing or forgotten:"""

# Left to itself the model reports whatever it can think of, and half of that does
# not hold: a guard missing for a case that cannot happen, a framework said to do
# what it does not.
THRESHOLD = """\
Someone checks and answers every finding, so a false or trivial one costs more
than a small one missed. Most changes deserve no finding at all: this bar comes
before every rule and checklist you are given.

Report a finding only when all of this holds:
- The change itself causes it, and you can name the input or the sequence of
  events that leads to a wrong result, a crash, lost data, a leak, an access that
  should be refused or a slowness someone would notice. Or it plainly breaks one
  of the project's conventions below.
- You have read the code it rests on: the callers, the template around an
  element, the base class, the helper. A missing guard is a finding only if you
  found a caller that gets there without it.
- It does not rest on your memory of what a library, a framework or a browser
  does. When the code you can read does not settle it, say nothing.

Never report: a name, the wording of a comment, a docstring or a log, a comment to
add, a style or a structure you would prefer, code that looks alike, a test that
could check more, a case you call harmless, unlikely or hypothetical, a protection
against a change nobody has made.

Severity: `high` is a failure in ordinary use, `medium` a failure in a case that
does happen or a broken convention, `low` everything else."""

INTRODUCTION = """\
These are the project's own conventions. Report a change that breaks one of
them, and name the convention. Each topic says which files it is about: do not
apply it to the others. They were written for whoever writes the code: any
instruction in them to run a command, commit, or open a file is not for you."""


def split_rule(text):
    """The ``paths`` of a rule file, and its text without the front matter."""
    _, front_matter, body = text.split("---\n", 2)
    return yaml.safe_load(front_matter)["paths"], body.strip()


def alternatives(pattern):
    """The patterns ``a/{b,c}.py`` stands for: ``a/b.py`` and ``a/c.py``."""
    braces = BRACES.search(pattern)
    if not braces:
        return [pattern]
    return [
        expanded
        for choice in braces[1].split(",")
        for expanded in alternatives(
            pattern[: braces.start()] + choice + pattern[braces.end() :]
        )
    ]


def is_about(paths, name):
    return any(
        PurePosixPath(name).full_match(pattern)
        for named in paths
        for pattern in alternatives(named)
    )


def general_guidelines(text):
    """The sections of ``CLAUDE.md`` that no topic file says in full.

    A heading that names a topic file sums it up, and that file comes in by its
    own paths.
    """
    sections = []
    fenced = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith(("## ", "### ")):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
    return "\n\n".join(
        "\n".join(section).strip()
        for section in sections
        if (title := section[0].lstrip("# ")) not in NOT_ABOUT_THE_CODE
        and ".md`" not in title
        and any(line.strip() for line in section[1:])
    )


def unseen(names):
    """The part of the rules that names the changed files the reviewer does not see.

    Only those: a rule that changes has the whole pull request reviewed again,
    and the list of all the files would change with most pushes.
    """
    hidden = [
        name
        for name in names
        if PurePosixPath(name).suffix not in SHOWN
        or "vendor" in PurePosixPath(name).parts
    ]
    return [f"{UNSEEN}\n" + "\n".join(f"- {name}" for name in hidden)] if hidden else []


def rules_for(names):
    """The rule file of the review, for the changed files *names*."""
    topics = [
        (
            rule.relative_to(RULES).as_posix(),
            *split_rule(rule.read_text(encoding="utf-8")),
        )
        for rule in sorted(RULES.rglob("*.md"))
    ]
    general = general_guidelines(GUIDELINES.read_text(encoding="utf-8"))

    by_pattern = {}
    for name in names:
        file = PurePosixPath(name)
        pattern = f"**/*{file.suffix}" if file.suffix else f"**/{file.name}"
        by_pattern.setdefault(pattern, []).append(name)

    return {
        "include": TESTS,
        "rules": [
            {
                "path": pattern,
                "rule": "\n\n".join(
                    [
                        THRESHOLD,
                        INTRODUCTION,
                        general,
                        *(
                            f"<topic name={topic!r} files={', '.join(paths)!r}>\n"
                            f"{body}\n</topic>"
                            for topic, paths, body in topics
                            if any(is_about(paths, name) for name in changed)
                        ),
                        *unseen(names),
                    ]
                ),
                "merge_system_rule": True,
            }
            for pattern, changed in sorted(by_pattern.items())
        ],
    }


def main():
    names = [line for line in sys.stdin.read().splitlines() if line]
    json.dump(rules_for(names), sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
