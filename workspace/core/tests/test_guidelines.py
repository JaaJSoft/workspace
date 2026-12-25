"""The rule files of ``.claude/rules`` come in with the files they are about.

Each names them in its ``paths``. A pattern that matches nothing fails without
a word: a file is moved, a folder renamed, and the rule never comes in again.
One that names a single file is a rename away from it, and never sees the file
added next to it. Nor does anyone open by hand a rule file that ``CLAUDE.md``
does not name.
"""

import re
from glob import iglob
from pathlib import Path

import yaml
from django.conf import settings
from django.test import SimpleTestCase

ROOT = Path(settings.BASE_DIR)
GUIDELINES = ROOT / "CLAUDE.md"
RULES = ROOT / ".claude" / "rules"
SKILLS = ROOT / ".claude" / "skills"

BRACES = re.compile(r"\{([^{}]*)\}")
RULE_NAME = re.compile(
    r"`(?:\.claude/rules/)?((?:backend|frontend|project)/[\w-]+\.md)`"
)


def _paths(rule):
    _, front_matter, _ = rule.read_text(encoding="utf-8").split("---\n", 2)
    return yaml.safe_load(front_matter)["paths"]


def _alternatives(pattern):
    """The patterns ``a/{b,c}.py`` stands for: ``a/b.py`` and ``a/c.py``."""
    braces = BRACES.search(pattern)
    if not braces:
        return [pattern]
    return [
        expanded
        for choice in braces[1].split(",")
        for expanded in _alternatives(
            pattern[: braces.start()] + choice + pattern[braces.end() :]
        )
    ]


def _matches_something(pattern):
    found = iglob(pattern, root_dir=ROOT, recursive=True, include_hidden=True)
    return next(found, None) is not None


def _patterns():
    """``(rule file, pattern)`` for every place a rule names."""
    return [
        (rule.relative_to(RULES).as_posix(), pattern)
        for rule in sorted(RULES.rglob("*.md"))
        for named in _paths(rule)
        for pattern in _alternatives(named)
    ]


class RuleFilesTests(SimpleTestCase):
    def test_every_pattern_matches_a_file(self):
        patterns = _patterns()
        self.assertTrue(patterns)
        dead = [named for named in patterns if not _matches_something(named[1])]
        self.assertEqual(dead, [], "patterns that no longer match anything")

    def test_no_pattern_names_a_single_file(self):
        # At the root, the name is the one a tool looks for (pyproject.toml).
        single = [
            (rule, pattern)
            for rule, pattern in _patterns()
            if "*" not in pattern and "/" in pattern
        ]
        self.assertEqual(single, [], "name a module, a layer or a word instead")

    def test_the_guidelines_name_every_rule_file(self):
        guidelines = GUIDELINES.read_text(encoding="utf-8")
        unnamed = [
            name
            for rule in sorted(RULES.rglob("*.md"))
            if (name := rule.relative_to(RULES).as_posix()) not in guidelines
            # Named once for all of them, as modules/<module>.md.
            and not (name.startswith("modules/") and _is_module(rule.stem))
        ]
        self.assertEqual(unnamed, [])

    def test_every_rule_file_named_exists(self):
        sources = [GUIDELINES, *RULES.rglob("*.md"), *SKILLS.rglob("*.md")]
        missing = [
            f"{source.relative_to(ROOT)}: {name}"
            for source in sources
            for name in RULE_NAME.findall(source.read_text(encoding="utf-8"))
            if not (RULES / name).is_file()
        ]
        self.assertEqual(missing, [])


def _is_module(name):
    return (ROOT / "workspace" / name / "apps.py").is_file()
