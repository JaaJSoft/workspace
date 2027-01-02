import json
import unicodedata
from pathlib import Path

from django.test import SimpleTestCase

from workspace.common.text import caseless, fold_text, words

# Shared with tests/js/text.test.js: foldText on the page folds them alike.
EXAMPLES = json.loads(
    (Path(__file__).parent / "fold_text_examples.json").read_text(encoding="utf-8")
)


class FoldTextTests(SimpleTestCase):
    def test_folds_every_shared_example(self):
        for text, folded in EXAMPLES:
            with self.subTest(text=text):
                self.assertEqual(fold_text(text), folded)

    def test_strips_accents_and_case(self):
        self.assertEqual(fold_text("Hélène Çédille"), "helene cedille")

    def test_an_accented_and_a_plain_spelling_fold_alike(self):
        self.assertEqual(fold_text("JOSÉ"), fold_text("jose"))

    def test_splits_compatibility_forms_and_casefolds(self):
        self.assertEqual(fold_text("ﬁnal Straße"), "final strasse")

    def test_leaves_letters_without_a_decomposition(self):
        self.assertEqual(fold_text("Øystein Œuvre"), "øystein œuvre")

    def test_none_is_empty(self):
        self.assertEqual(fold_text(None), "")

    def test_folding_by_character_gives_what_the_whole_text_does(self):
        # Marks in either order, a composed letter followed by one more mark,
        # Hangul, which decomposes by rule, and marks on nothing.
        for text in (
            "e\u0323\u0302 e\u0302\u0323",
            "\u1ec7\u0301",
            "한국어 각",
            "\u0301a\u0345",
        ):
            with self.subTest(text=ascii(text)):
                whole = "".join(
                    c
                    for c in unicodedata.normalize("NFKD", text)
                    if not unicodedata.combining(c)
                ).casefold()
                self.assertEqual(fold_text(text), whole)

    def test_ascii_folds_as_the_full_unicode_path_does(self):
        every_ascii = "".join(map(chr, range(128)))
        decomposed = unicodedata.normalize("NFKD", every_ascii)
        unicode_path = "".join(
            c for c in decomposed if not unicodedata.combining(c)
        ).casefold()
        self.assertEqual(fold_text(every_ascii), unicode_path)


class CaselessTests(SimpleTestCase):
    def test_case_variants_fold_alike(self):
        self.assertEqual(caseless("Été.TXT"), caseless("été.txt"))

    def test_composed_and_decomposed_accents_fold_alike(self):
        self.assertEqual(caseless("é.txt"), caseless("é.txt"))

    def test_accents_still_count(self):
        self.assertNotEqual(caseless("é.txt"), caseless("e.txt"))

    def test_folds_beyond_ascii(self):
        self.assertEqual(caseless("ΣΟΦΙΑ Straße"), caseless("σοφια strasse"))


class WordsTests(SimpleTestCase):
    def test_words_come_in_order_without_what_separates_them(self):
        self.assertEqual(
            words("l'été, foo_bar-12 (x)"), ["l", "été", "foo_bar", "12", "x"]
        )

    def test_a_number_written_as_a_sign_is_a_word(self):
        self.assertEqual(
            words("m\u00b2 \u00bd \u2460"), ["m\u00b2", "\u00bd", "\u2460"]
        )

    def test_an_accent_typed_apart_stays_in_its_word(self):
        word = unicodedata.normalize("NFD", "été")
        self.assertEqual(words(f"{word} 2026"), [word, "2026"])

    def test_nothing_gives_nothing(self):
        self.assertEqual(words(None), [])
        self.assertEqual(words(" - "), [])
