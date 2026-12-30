import codecs

from django.test import SimpleTestCase

from workspace.common.text_decoding import decode_text

TEXT = "Prénom;Ville\nHélène;Besançon – 25 €\n"


class DecodeTextTests(SimpleTestCase):
    def test_text_is_read_in_the_encoding_it_was_written_in(self):
        for data, encoding in (
            (TEXT.encode(), "UTF-8"),
            (TEXT.encode("utf-8-sig"), "UTF-8"),
            (TEXT.encode("cp1252"), "Windows-1252"),
            (codecs.BOM_UTF16_LE + TEXT.encode("utf-16-le"), "UTF-16"),
            (codecs.BOM_UTF16_BE + TEXT.encode("utf-16-be"), "UTF-16"),
            (codecs.BOM_UTF32_LE + TEXT.encode("utf-32-le"), "UTF-32"),
            (codecs.BOM_UTF32_BE + TEXT.encode("utf-32-be"), "UTF-32"),
        ):
            with self.subTest(start=data[:4], encoding=encoding):
                self.assertEqual(decode_text(data), (TEXT, encoding))

    def test_nothing_is_an_empty_utf_8_text(self):
        self.assertEqual(decode_text(b""), ("", "UTF-8"))

    def test_what_is_no_text_is_not_read(self):
        for name, data in (
            ("binary", b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"),
            ("a byte Windows-1252 leaves undefined", b"\x81\x8d\xff"),
            ("UTF-16 cut in the middle of a character", TEXT.encode("utf-16")[:-1]),
        ):
            with self.subTest(name):
                self.assertIsNone(decode_text(data))
