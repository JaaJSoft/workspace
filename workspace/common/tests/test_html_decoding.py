from django.test import SimpleTestCase

from workspace.common.html_decoding import decode_html


def _page(text, declaration, encoding):
    return (
        f"<html><head>{declaration}</head><body><p>{text}</p></body></html>"
    ).encode(encoding)


class DecodeHtmlTests(SimpleTestCase):
    def test_the_charset_a_page_declares_is_the_one_it_is_read_in(self):
        for charset, text in (
            ("iso-8859-1", "Un été à la plage"),
            ("windows-1251", "Привет мир"),
            ("shift_jis", "日本語のページ"),
        ):
            for declaration in (
                f'<meta charset="{charset}">',
                f'<meta http-equiv="Content-Type" content="text/html; charset={charset}">',
            ):
                with self.subTest(declaration=declaration):
                    document = _page(text, declaration, charset)
                    self.assertIn(text, decode_html(document))

    def test_a_charset_is_read_as_browsers_read_it(self):
        # Pages said to be in Latin-1 are in windows-1252, which adds these.
        document = _page("“5 €”", '<meta charset="iso-8859-1">', "windows-1252")
        self.assertIn("“5 €”", decode_html(document))

        document = _page("日本語", '<meta charset="x-sjis">', "shift_jis")
        self.assertIn("日本語", decode_html(document))

    def test_the_headers_win_over_the_page(self):
        document = _page("été", '<meta charset="windows-1251">', "utf-8")
        self.assertIn("été", decode_html(document, "utf-8"))

    def test_a_header_naming_a_charset_as_python_does_is_understood(self):
        self.assertIn("été", decode_html(_page("été", "", "latin-1"), "latin-1"))

    def test_an_unknown_charset_in_the_headers_leaves_it_to_the_page(self):
        document = _page("Привет", '<meta charset="windows-1251">', "windows-1251")
        self.assertIn("Привет", decode_html(document, "no-such-charset"))

    def test_a_byte_order_mark_wins_and_is_not_text(self):
        document = b"\xef\xbb\xbf" + _page("été", "", "utf-8")
        text = decode_html(document, "iso-8859-1")
        self.assertTrue(text.startswith("<html>"))
        self.assertIn("été", text)

    def test_without_a_usable_declaration_a_page_is_utf_8(self):
        for declaration in ("", '<meta charset="nope">', '<meta charset="utf-16">'):
            with self.subTest(declaration=declaration):
                self.assertIn("été", decode_html(_page("été", declaration, "utf-8")))

    def test_a_stray_byte_costs_one_character(self):
        document = _page("Un été à la plage", "", "utf-8") + b"\xff"
        self.assertIn("Un été à la plage", decode_html(document))

    def test_a_declaration_quoted_by_a_script_or_a_comment_is_not_one(self):
        quoted = '<meta charset="windows-1251">'
        for declaration in (f"<!-- {quoted} -->", f"<script>x = '{quoted}'</script>"):
            with self.subTest(declaration=declaration):
                self.assertIn("été", decode_html(_page("été", declaration, "utf-8")))

    def test_what_is_not_a_page_is_still_decoded(self):
        for document in (b"", b"<!-- -->", b"plain", b"\x00\x01"):
            with self.subTest(document=document):
                self.assertEqual(decode_html(document), document.decode())
