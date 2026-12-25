import mistune
from django.test import SimpleTestCase

from workspace.common.markdown import (
    balanced_url,
    headings,
    inline_text,
    links,
    syntax_tree,
    text_of,
)
from workspace.common.tests.deadline import deadline


def _links(markdown):
    return list(links(syntax_tree(markdown)))


class LinksTests(SimpleTestCase):
    def test_a_link_gives_its_text_and_its_address(self):
        self.assertEqual(
            _links("See [the *detail* page](https://a.org/x?y=1&z=2)."),
            [("the detail page", "https://a.org/x?y=1&z=2")],
        )

    def test_an_address_holding_parentheses_is_whole(self):
        self.assertEqual(
            _links("[a](https://a.org/P_(x)) [b](<https://a.org/P_(y)>)"),
            [("a", "https://a.org/P_(x)"), ("b", "https://a.org/P_(y)")],
        )

    def test_a_reference_link_is_a_link(self):
        self.assertEqual(
            _links("[the page][1]\n\n[1]: https://a.org/"),
            [("the page", "https://a.org/")],
        )

    def test_a_link_in_a_list_a_quote_or_a_table_is_found(self):
        markdown = (
            "- [a](https://a.org)\n\n> [b](https://b.org)\n\n"
            "| x |\n|---|\n| [c](https://c.org) |\n"
        )
        self.assertEqual([text for text, _ in _links(markdown)], ["a", "b", "c"])

    def test_code_and_images_hold_no_link(self):
        self.assertEqual(
            _links(
                "`[a](https://a.org)`\n\n```\n[b](https://b.org)\n```\n\n"
                "![c](https://c.org/c.png)"
            ),
            [],
        )

    def test_an_international_host_reads_as_written(self):
        self.assertEqual(_links("[a](https://é.com/x)"), [("a", "https://é.com/x")])
        self.assertEqual(
            _links("[a](https://É.com:8080/x)"), [("a", "https://É.com:8080/x")]
        )

    def test_a_host_is_never_read_as_another_one(self):
        # The user name and the port are no part of the host; what the others
        # encode would, written out, end it early or make no address at all.
        for address, read in (
            ("https://a%2Fb@é.com/x", "https://a%2Fb@é.com/x"),
            ("https://é.com:%38%30/x", "https://é.com:%38%30/x"),
            ("https://é%2Fb.com/x", "https://%C3%A9%2Fb.com/x"),
            ("https://é%40b.com/x", "https://%C3%A9%40b.com/x"),
            ("https://a.org%EF%BC%8F.com/x", "https://a.org%EF%BC%8F.com/x"),
        ):
            with self.subTest(address=address):
                self.assertEqual(_links(f"[a]({address})"), [("a", read)])


class HeadingsTests(SimpleTestCase):
    def test_both_ways_of_writing_a_heading(self):
        self.assertEqual(
            list(headings(syntax_tree("Title\n=====\n\n## A **bold** one\n\ntext"))),
            [(1, "Title"), (2, "A bold one")],
        )

    def test_a_comment_in_a_code_block_is_no_heading(self):
        self.assertEqual(
            list(headings(syntax_tree("```sh\n# update\napt update\n```"))), []
        )


class TextTests(SimpleTestCase):
    def test_the_markup_goes_and_the_text_stays(self):
        self.assertEqual(
            inline_text("**a** _b_ `c_d` [e](https://a.org) ![f](g.png) 2 * 3 * 4"),
            "a b c_d e f 2 * 3 * 4",
        )

    def test_entities_are_read_and_html_dropped(self):
        self.assertEqual(inline_text("Tom &amp; <b>Jerry</b>"), "Tom & Jerry")

    def test_a_line_break_stays_one(self):
        (paragraph,) = syntax_tree("one\ntwo  \nthree")
        self.assertEqual(text_of(paragraph["children"]), "one\ntwo\nthree")


class BalancedUrlTests(SimpleTestCase):
    def setUp(self):
        self.render = mistune.create_markdown(plugins=[balanced_url])

    def assertLinks(self, text, address):
        self.assertIn(f'<a href="{address}">{address}</a>', self.render(text))

    def test_a_parenthesis_the_address_opened_is_part_of_it(self):
        self.assertLinks("https://x.org/P_(x) is", "https://x.org/P_(x)")
        self.assertLinks("https://x.org/P_(x)_y", "https://x.org/P_(x)_y")

    def test_what_ends_the_sentence_is_not(self):
        for text in (
            "(see https://x.org/a)",
            "https://x.org/a.",
            "https://x.org/a, and",
            "**https://x.org/a**",
            "really https://x.org/a?!",
        ):
            with self.subTest(text=text):
                self.assertLinks(text, "https://x.org/a")

    def test_the_text_after_the_address_is_kept(self):
        self.assertIn("</a>).", self.render("(see https://x.org/P_(x))."))

    def test_an_address_in_the_text_of_a_link_is_not_another_link(self):
        html = self.render("[https://x.org/a](https://y.org)")
        self.assertEqual(html.count("<a "), 1)

    def test_a_scheme_alone_is_text(self):
        self.assertNotIn("<a ", self.render("type https:// first"))

    def test_a_long_run_of_punctuation_is_read_in_one_pass(self):
        for tail in (".", ")", "(", "()", "*"):
            with self.subTest(tail=tail), deadline(5):
                self.render("http://a.org/" + tail * 60_000 + "x")
