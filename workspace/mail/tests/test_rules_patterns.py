"""The compile bounds a mail rule's regular expression is read against.

``regex.compile`` writes a bounded repeat's contents out once per repetition,
and once more for the loop body when the repeat is open, so what a costly
pattern is measured by is its expansion - the number of atoms the compiler
would write out - read off the pattern's text, before anything is compiled.
"""

from django.test import SimpleTestCase

from workspace.mail.services.rules.patterns import (
    MAX_PATTERN_LENGTH,
    pattern_expansion,
    pattern_within_bounds,
)


class PatternExpansionTests(SimpleTestCase):
    def test_the_shapes_a_rule_writes(self):
        for pattern, expansion in (
            ("urgent", 6),
            (r"^alice@.*\.com$", 13),  # ".*" is one loop node, "\." one atom
            (r"\bété\b", 5),
            ("a{2}b{3}", 5),
            ("(?:ab){3}", 6),
            ("[a-z]{2}", 2),
            ("x(?:a{2})y", 4),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_repeat_writes_its_minimum_and_its_loop_body(self):
        for pattern, expansion in (
            ("a{5}", 5),  # exact: five copies, no loop body
            ("a{5,}", 6),  # open: five copies and one for the loop body
            ("a{5,9}", 6),
            ("a+", 2),  # one copy and one for the loop body
            ("a*", 1),  # a minimum of zero writes the contents once
            ("a?", 1),
            ("a{0,5}", 1),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_an_open_repeat_doubles_at_every_level(self):
        # The engine writes the contents out again inside the loop, so the
        # cost doubles at each nesting level instead of adding one.
        self.assertEqual(pattern_expansion("(?:a+)+"), 4)
        self.assertEqual(pattern_expansion("(?:(?:a+)+)+"), 8)

    def test_the_engine_reads_an_unshaped_brace_as_text(self):
        for pattern, expansion in (
            ("a{}", 3),
            ("a{,}", 4),
            ("a{x}", 4),
            ("a{5", 3),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_brace_inside_a_class_is_text(self):
        # The rare valid pattern a text scan could refuse: [a{5000}] is one
        # class whose members are text, not a repeat of five thousand.
        self.assertEqual(pattern_expansion("[a{5000}]"), 1)

    def test_the_expansion_is_the_product_of_the_nested_minimums(self):
        for pattern, expansion in (
            ("(?:a{99}){99}", 9801),
            ("(?:(?:a{99}){99}){99}", 970299),
            ("(?:a{1000}){1000}", 1000000),
            ("(?:ab|cd){50000}", 250000),
            ("(?:ab){3,}", 8),  # three copies and one for the loop body
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_minimum_of_zero_still_compiles_its_contents(self):
        # The engine compiles the body once even under a zero minimum; only
        # its repetition is free.
        for pattern, expansion in (
            ("a{0,1000000}", 1),
            ("(?:a{1000}){0,1000}", 1000),
            ("(?:a*){0,999}", 1),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_repeat_over_a_zero_minimum_still_writes_its_copies(self):
        # The inner body is written once per outer copy, so the outer
        # minimum alone is the whole cost.
        self.assertEqual(pattern_expansion("(?:a*){100000}"), 100000)

    def test_a_comment_or_a_flag_group_leaves_the_repeat_with_the_atom_before(self):
        # The engine skips what carries no body, and the repeat that follows
        # belongs to the atom before it, not to the skipped construct.
        self.assertEqual(pattern_expansion("(?i)urgent"), 6)
        self.assertEqual(pattern_expansion("(?#note)(?:ab){3}"), 6)
        self.assertEqual(pattern_expansion("(?:a{1000})(?i){2}"), 2000)

    def test_a_group_prefix_is_not_content(self):
        # The name and the lookaround's text are the group's, not atoms:
        # counting them refused patterns the engine compiles instantly.
        self.assertEqual(pattern_expansion("(?P<reference>[A-Z]){900}"), 900)
        self.assertEqual(pattern_expansion("(?=a{2}){3}"), 6)


class PatternBoundsTests(SimpleTestCase):
    def test_the_patterns_that_crowded_the_process_are_refused(self):
        for pattern in (
            "a{100000}",
            "(?:a{1000}){1000}",
            "(?:(?:a{99}){99}){99}",
            "(?:ab|cd){50000}",
            "(?:" * 20 + "ab" + "c)+" * 20,  # nested open repeats double
            "(?:(?:ab|cd){500000})*",  # a zero minimum keeps the body
            "(?:(?:a{1000}){3000})?",
            "(?:(?:ab|cd){999})(?#){999}",  # a comment hides the repeat
            "(?:a{1000})(?i){1000}",  # a flag group hides it too
            "(?#[)(?:a{101}){101}",  # ... and a bracket inside a comment
            "(?x)a{1 000000}",  # verbose mode re-reads the braces
            "(?i:abc)(?:(?:a{101}){101})",  # a scoped group keeps its body
        ):
            with self.subTest(pattern=pattern):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_verbose_mode_is_refused_whatever_it_holds(self):
        # The engine ignores whitespace and comments even inside the braces,
        # so the counts are not the ones the text shows.
        for pattern in ("(?x)urgent", "(?x:a{1})", "(?ix)urgent", "(?-x)urgent"):
            with self.subTest(pattern=pattern):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_the_patterns_that_cost_nothing_are_kept(self):
        for pattern in (
            "urgent",
            "a{0,1000000}",
            "(?:a{1000}){0,1000}",
            r"\bété\b",
            "(?i)urgent",
            "(?#note)urgent",
            "(?P<reference>[A-Z]){900}",
            "|".join(f"alice{i}@example.com" for i in range(30)),
        ):
            with self.subTest(pattern=pattern):
                self.assertTrue(pattern_within_bounds(pattern))

    def test_the_expansion_bound(self):
        self.assertTrue(pattern_within_bounds("a{10000}"))  # exactly at the bound
        self.assertFalse(pattern_within_bounds("a{10001}"))
        self.assertTrue(pattern_within_bounds("(?:a{99}){99}"))  # 9801, under

    def test_the_length_bound(self):
        self.assertTrue(pattern_within_bounds("a" * MAX_PATTERN_LENGTH))
        self.assertFalse(pattern_within_bounds("a" * (MAX_PATTERN_LENGTH + 1)))
