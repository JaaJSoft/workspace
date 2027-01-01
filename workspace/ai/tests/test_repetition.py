from django.test import SimpleTestCase

from workspace.ai.services.repetition import is_copy, says_again, without_loops

WALK = "Shall we go for a walk by the river this evening?"
DINNER = "I could cook the lasagna you liked last week."
FILM = "There is that film you wanted to see, at nine."
SAME_RETURN = 'return "This is the shared default message."'
FUNCTIONS = "\n\n".join(
    f"```python\ndef {name}():\n    {SAME_RETURN}\n```" for name in ("a", "b", "c")
)


class SaysAgainTests(SimpleTestCase):
    def test_a_text_going_round_in_circles(self):
        self.assertTrue(says_again("\n\n".join([WALK, DINNER, FILM] * 4)))

    def test_a_text_that_says_each_thing_once(self):
        self.assertFalse(says_again("\n\n".join([WALK, DINNER, FILM])))

    def test_new_words_before_an_old_line_are_not_enough(self):
        self.assertTrue(says_again(f"(She smiles at you again)\n\n{WALK}", [WALK]))

    def test_one_line_in_common_among_others_is_enough(self):
        self.assertFalse(says_again("\n".join([WALK, DINNER, FILM]), [WALK]))

    def test_case_and_spacing_make_no_difference(self):
        self.assertTrue(says_again(f"  {WALK.upper()}  ", [WALK]))

    def test_short_lines_come_back_in_any_text(self):
        self.assertFalse(says_again("Hi!\nHi!\nHi!", ["Hi!"]))

    def test_code_may_hold_the_same_line_twice(self):
        self.assertFalse(says_again(FUNCTIONS))
        self.assertFalse(says_again(FUNCTIONS, [FUNCTIONS]))

    def test_an_empty_text_repeats_nothing(self):
        self.assertFalse(says_again("", [WALK]))
        self.assertFalse(says_again("\n \n", [""]))


class IsCopyTests(SimpleTestCase):
    def test_the_whole_text_has_to_match(self):
        self.assertTrue(is_copy(WALK, [DINNER, WALK]))
        self.assertFalse(is_copy(f"{WALK} {DINNER}", [DINNER, WALK]))

    def test_a_short_answer_may_be_given_twice(self):
        self.assertFalse(is_copy("Yes, of course!", ["Yes, of course!"]))


class WithoutLoopsTests(SimpleTestCase):
    def test_a_loop_is_read_once(self):
        looping = "\n\n".join([WALK, DINNER] * 5)

        self.assertEqual(without_loops(looping).split(), f"{WALK} {DINNER}".split())

    def test_the_code_around_a_loop_is_left_whole(self):
        looping = "\n\n".join([FUNCTIONS, *[WALK, DINNER, "Well?"] * 8])

        read = without_loops(looping)

        self.assertEqual(read.count(WALK), 1)
        self.assertEqual(read.count("Well?"), 1)
        self.assertTrue(read.startswith(FUNCTIONS))

    def test_a_text_without_a_loop_is_left_as_it_is(self):
        text = f"{WALK}\n\n- a\n- a\n\n{DINNER}  \n"

        self.assertEqual(without_loops(text), text)
