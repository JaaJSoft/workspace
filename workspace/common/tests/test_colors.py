from django.test import SimpleTestCase

from workspace.common.colors import HEX_COLOR


class HexColorTests(SimpleTestCase):
    def test_six_digits_after_a_hash(self):
        for value in ("#a855f7", "#A855F7", "#000000"):
            with self.subTest(value=value):
                self.assertIsNotNone(HEX_COLOR.search(value))

    def test_anything_around_them_is_refused(self):
        for value in (
            "a855f7",
            "#a855f",
            "#a855f70",
            "#a855fg",
            "#a855f7\n",
            " #a855f7",
        ):
            with self.subTest(value=value):
                self.assertIsNone(HEX_COLOR.search(value))
