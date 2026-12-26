"""The compile bounds a mail rule's regular expression is read against.

``regex.compile`` writes a bounded repeat's minimum out once per repetition,
so what a costly pattern is measured by is its expansion - the number of
atoms the compiler would write out - read off the pattern's text, before
anything is compiled.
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

    def test_a_repeat_writes_its_minimum_and_leaves_its_tail_a_node(self):
        for pattern, expansion in (
            ("a{5}", 5),  # exact: five copies, nothing left over
            ("a{5,}", 6),  # open: five copies and the loop node
            ("a{5,9}", 6),
            ("a+", 2),
            ("a*", 1),  # a minimum of zero stays one loop node
            ("a?", 1),
            ("a{0,5}", 1),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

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
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_minimum_of_zero_costs_nothing_at_any_nesting(self):
        for pattern in ("a{0,1000000}", "(?:a{1000}){0,1000}", "(?:a*){0,999}"):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), 1)

    def test_a_repeat_over_a_zero_minimum_still_writes_its_copies(self):
        # The inner loop node is written once per outer copy, so the outer
        # minimum alone is the whole cost.
        self.assertEqual(pattern_expansion("(?:a*){100000}"), 100000)


class PatternBoundsTests(SimpleTestCase):
    def test_the_patterns_that_crowded_the_process_are_refused(self):
        for pattern in (
            "a{100000}",
            "(?:a{1000}){1000}",
            "(?:(?:a{99}){99}){99}",
            "(?:ab|cd){50000}",
        ):
            with self.subTest(pattern=pattern):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_the_patterns_that_cost_nothing_are_kept(self):
        for pattern in ("urgent", "a{0,1000000}", "(?:a{1000}){0,1000}", r"\bété\b"):
            with self.subTest(pattern=pattern):
                self.assertTrue(pattern_within_bounds(pattern))

    def test_the_expansion_bound(self):
        self.assertTrue(pattern_within_bounds("a{10000}"))  # exactly at the bound
        self.assertFalse(pattern_within_bounds("a{10001}"))
        self.assertTrue(pattern_within_bounds("(?:a{99}){99}"))  # 9801, under

    def test_the_length_bound(self):
        self.assertTrue(pattern_within_bounds("a" * MAX_PATTERN_LENGTH))
        self.assertFalse(pattern_within_bounds("a" * (MAX_PATTERN_LENGTH + 1)))
