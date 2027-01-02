"""The compile bounds a mail rule's regular expression is read against.

``regex.compile`` writes a bounded repeat's contents out once per repetition,
and once more for the loop body when the repeat is open, so what a costly
pattern is measured by is its expansion - the number of nodes the compiler
would write out - counted on the syntax tree of the engine's own parser, before
anything is compiled.
"""

from functools import partial

import regex
from django.test import SimpleTestCase

from workspace.mail.services.rules import patterns
from workspace.mail.services.rules.patterns import MAX_PATTERN_LENGTH

# The case ignored, as a rule runs unless it asks otherwise.
pattern_expansion = partial(patterns.pattern_expansion, flags=regex.IGNORECASE)
pattern_within_bounds = partial(patterns.pattern_within_bounds, flags=regex.IGNORECASE)


class PatternExpansionTests(SimpleTestCase):
    def test_the_shapes_a_rule_writes(self):
        for pattern, expansion in (
            ("urgent", 6),
            (r"^alice@.*\.com$", 14),  # ".*" is a loop and its body, "\." one atom
            (r"\bété\b", 5),
            ("a{2}b{3}", 7),
            ("(?:ab){3}", 7),
            ("[a-z]{2}", 3),
            ("x(?:a{2})y", 5),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_repeat_writes_its_minimum_and_its_loop_body(self):
        # One more in each: the node of the repeat itself.
        for pattern, expansion in (
            ("a{5}", 6),  # exact: five copies, no loop body
            ("a{5,}", 7),  # open: five copies and one for the loop body
            ("a{5,9}", 7),
            ("a+", 3),  # one copy and one for the loop body
            ("a*", 2),  # a minimum of zero writes the contents once
            ("a?", 2),
            ("a{0,5}", 2),
            ("a{,}", 2),  # "a*", both counts left out
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_an_open_repeat_doubles_at_every_level(self):
        # The engine writes the contents out again inside the loop, so the
        # cost doubles at each nesting level instead of adding one.
        self.assertEqual(pattern_expansion("(?:a+)+"), 7)
        self.assertEqual(pattern_expansion("(?:(?:a+)+)+"), 15)

    def test_the_engine_reads_an_unshaped_brace_as_text(self):
        for pattern, expansion in (
            ("a{}", 3),
            ("a{x}", 4),
            ("a{5", 3),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_brace_inside_a_class_is_text(self):
        # A class and its seven members, and no repeat of five thousand.
        self.assertEqual(pattern_expansion("[a{5000}]"), 8)

    def test_the_expansion_is_the_product_of_the_nested_minimums(self):
        for pattern, expansion in (
            ("(?:a{99}){99}", 9901),
            ("(?:(?:a{99}){99}){99}", 980200),
            ("(?:a{1000}){1000}", 1001001),
            ("(?:ab|cd){50000}", 250001),
            ("(?:ab){3,}", 9),  # three copies and one for the loop body
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_minimum_of_zero_still_compiles_its_contents(self):
        # The engine compiles the body once even under a zero minimum; only
        # its repetition is free.
        for pattern, expansion in (
            ("a{0,1000000}", 2),
            ("(?:a{1000}){0,1000}", 1002),
            ("(?:a*){0,999}", 3),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)

    def test_a_repeat_over_a_zero_minimum_still_writes_its_copies(self):
        # The inner loop and its body are written once per outer copy.
        self.assertEqual(pattern_expansion("(?:a*){100000}"), 200001)

    def test_a_comment_or_a_flag_group_leaves_the_repeat_with_the_atom_before(self):
        # The engine skips what carries no body, and the repeat that follows
        # belongs to the atom before it, not to the skipped construct.
        self.assertEqual(pattern_expansion("(?i)urgent"), 6)
        self.assertEqual(pattern_expansion("(?#note)(?:ab){3}"), 7)
        self.assertEqual(pattern_expansion("(?:a{1000})(?i){2}"), 2003)

    def test_a_group_prefix_is_not_content(self):
        # The name and the lookaround's text are the group's, not atoms:
        # counting them refused patterns the engine compiles instantly.
        self.assertEqual(pattern_expansion("(?P<reference>[A-Z]){900}"), 1801)
        self.assertEqual(pattern_expansion("(?=a{2}){3}"), 13)

    def test_what_surrounds_an_atom_is_written_out_with_it(self):
        for pattern, expansion in (
            ("(a)", 2),
            ("((a))", 3),
            ("(?=a)", 2),
            ("(?>a)", 2),
            ("(?:a){e<=1}", 2),
            ("(?:(?:a))", 1),  # holds nothing of its own: the engine drops it
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern_expansion(pattern), expansion)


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

    def test_a_repeat_is_counted_on_the_atom_the_engine_gives_it_to(self):
        # Each holds a million atoms, and something between the group and its
        # repeat that a reading of the text alone takes for the repeated atom.
        for pattern in (
            "(?:a{1000})(?V1){1000}",  # a flag with a digit in its name
            "(?:a{1000})(?V0){1000}",
            "(?xV1)a{1 000000}",  # verbose mode next to one
            r"(?:a{1000})(?#\)[){1000}",  # an escaped paren inside a comment
            "(?:a{1000}){e<=0}{1000}",  # a fuzzy constraint that allows nothing
            "[[:alpha:](?#](?:a{1000}){1000}",  # a class after a named one
            "[[:alpha:][](?:a{1000}){1000}]",
            "(?V1)[[a](?#](?:a{1000}){1000}",  # a class inside a class
        ):
            with self.subTest(pattern=pattern):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_what_is_small_to_write_is_counted_too(self):
        # A group holding nothing, the members of a class and the strings they
        # fold to are written out with every copy of what surrounds them.
        wide = "".join(chr(0x4E00 + 2 * i) for i in range(1900))
        for pattern in (
            "(?:" + "()" * 900 + "a){9999}",
            f"[{wide}]{{9999}}",
            r"(?V1)[\p{L}_]{4999}",
            r"(?f)[\p{L}_]{4999}",
            r"(?V1)(?:\p{L}|_){4999}",  # an alternation the engine makes a class
            r"(?f)(?:(?:\p{L}|_)|-){3000}",
            r"(?V1)[\x01-\U0010ffff]{4999}",  # a class of one range
            r"(?V1)[[^\p{L}--a--\p{L}]_]{4000}",  # all but a difference, and "_"
            f"(?:(?:a){{e<=1:[{wide}]}}){{3000}}",  # what a typo may be
        ):
            with self.subTest(pattern=pattern[:20]):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_a_class_costs_no_folding_it_does_not_need(self):
        # Under full case folding the engine writes strings for the members of
        # a class that fold to several characters, and for these it has none.
        for pattern in (
            "(?V1)[a-z]{100}",
            r"(?V1)\p{L}{100}",  # a class on its own is matched as it is
            "(?V1)[^<>]{100}",  # and so is one that says what it is not
            r"(?V1)^[\w.+-]{1,64}@[a-z0-9-]{1,63}\.com$",
        ):
            with self.subTest(pattern=pattern):
                self.assertTrue(pattern_within_bounds(pattern))

    def test_a_deep_nesting_is_counted_at_every_level(self):
        # One letter and 90 groups around it: 4,000 letters, and 180 MB.
        for opening, closing in (
            ("(", ")"),
            ("(?=", ")"),
            ("(?>", ")"),
            ("(?:", "){e<=1}"),
        ):
            with self.subTest(opening=opening, closing=closing):
                nested = opening * 90 + "a" + closing * 90
                self.assertTrue(pattern_within_bounds(nested))
                self.assertFalse(pattern_within_bounds(f"(?:{nested}){{4000}}"))

    def test_the_copies_a_group_call_makes_are_counted(self):
        groups = "(" * 80 + "a{9000}" + ")" * 80
        calls = "".join(f"(?{n})" for n in range(1, 81))
        for pattern in (f"{groups}(?:{calls}){{e<=1}}", f"{groups}(?<={calls})"):
            with self.subTest(pattern=pattern[-12:]):
                self.assertFalse(pattern_within_bounds(pattern))
        # Balanced parentheses, what a call is written for.
        self.assertTrue(pattern_within_bounds(r"\((?:[^()]|(?R))*\)"))

    def test_a_called_group_is_counted_as_it_was_written(self):
        # The engine makes one class of the 800 branches, and not in the copy it
        # writes for the call: 480,000 of them, and 100 MB.
        group = "((?:" + "|".join("ab" * 400) + "){600})"
        self.assertTrue(pattern_within_bounds(group))
        for pattern in (
            f"{group}(?<=(?1))",
            f"{group}(?:(?1)){{e<=1}}",
            f"(?>{group})(?<=(?1))",
        ):
            with self.subTest(pattern=pattern[-16:]):
                self.assertFalse(pattern_within_bounds(pattern))

    def test_a_pattern_is_measured_with_the_case_it_runs_with(self):
        # One class with the case ignored, and 400 branches to write otherwise.
        pattern = "(?:" + "|".join(["a", "(?i:b)"] * 200) + "){1500}"
        self.assertTrue(patterns.pattern_within_bounds(pattern, regex.IGNORECASE))
        self.assertFalse(patterns.pattern_within_bounds(pattern, 0))

    def test_verbose_mode_is_counted_as_the_engine_reads_it(self):
        for pattern in ("(?x) urgent  # a note", "(?x:a{1})", "(?ix)urgent"):
            with self.subTest(pattern=pattern):
                self.assertTrue(pattern_within_bounds(pattern))

    def test_a_pattern_the_engine_cannot_read_is_left_to_its_own_error(self):
        for pattern in ("(urgent", "[a-", "a{2}{3}", "(?<n"):
            with self.subTest(pattern=pattern):
                self.assertTrue(pattern_within_bounds(pattern))

    def test_a_pattern_nested_too_deep_to_measure_is_refused(self):
        self.assertFalse(pattern_within_bounds("(" * 900 + "a" + ")" * 900))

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
        self.assertTrue(pattern_within_bounds("a{9999}"))  # exactly at the bound
        self.assertFalse(pattern_within_bounds("a{10000}"))
        self.assertTrue(pattern_within_bounds("(?:a{99}){99}"))  # 9901, under

    def test_the_length_bound(self):
        self.assertTrue(pattern_within_bounds("a" * MAX_PATTERN_LENGTH))
        self.assertFalse(pattern_within_bounds("a" * (MAX_PATTERN_LENGTH + 1)))
