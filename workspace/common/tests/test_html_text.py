from django.test import SimpleTestCase

from workspace.common.html_text import html_to_text

NEWSLETTER = (
    "<p>Hello <b>Bob</b>,</p>"
    "<p>Your   quarterly\n report is ready:</p>"
    "<ul><li>Revenue</li><li>Churn</li></ul>"
    "<table><tr><td>Q1</td><td>12</td></tr><tr><td>Q2</td><td>15</td></tr></table>"
    "<div>Line<br>break</div>"
    '<p>Read it <a href="https://example.com">online</a> &amp; reply.</p>'
)


class HtmlToTextTests(SimpleTestCase):
    def test_blocks_become_lines_and_paragraphs(self):
        self.assertEqual(
            html_to_text(NEWSLETTER),
            "Hello Bob,\n\n"
            "Your quarterly report is ready:\n\n"
            "- Revenue\n- Churn\n"
            "Q1 12\nQ2 15\n"
            "Line\nbreak\n\n"
            "Read it online & reply.",
        )

    def test_preformatted_text_keeps_its_spacing(self):
        self.assertEqual(html_to_text("<pre>  a\n    b</pre>"), "a\n    b")

    def test_consecutive_breaks_are_kept(self):
        self.assertEqual(html_to_text("one<br><br>two"), "one\n\ntwo")

    def test_nothing_readable_gives_nothing(self):
        self.assertEqual(html_to_text(""), "")
        self.assertEqual(html_to_text("   "), "")
        self.assertEqual(html_to_text('<img src="x">'), "")

    def test_scripts_and_styles_are_not_text(self):
        self.assertEqual(
            html_to_text("<style>.x{}</style>Hello<script>let a = 1;</script> you"),
            "Hello you",
        )

    def test_deep_nesting_does_not_overflow(self):
        html_to_text("<div>" * 5000 + "deep" + "</div>" * 5000)
