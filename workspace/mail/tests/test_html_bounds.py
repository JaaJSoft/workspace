"""A message's HTML costs time in proportion to its size, whatever its shape."""

import math
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TestCase

from workspace.common.tests.deadline import deadline
from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.services import html_bounds, imap_parse
from workspace.mail.services.imap_parse import sanitize_mail_html
from workspace.mail.services.imap_sync import sync_folder_messages
from workspace.mail.services.remote_images import has_remote_images
from workspace.mail.tests.imap_fake import FakeImapServer, fake_imap, raw_message

User = get_user_model()

SECONDS = 5


def large(html):
    """*html* after enough rows for the body to count as a large one."""
    row = "<tr><td>x</td></tr>"
    rows = row * math.isqrt(html_bounds.PLAIN_COST // len(row))
    return f"<table>{rows}</table>{html}"


class HostileHtmlTests(SimpleTestCase):
    def test_no_shape_keeps_the_sanitizer_busy(self):
        crowd = " ".join(f"a{i:x}" for i in range(60_000))
        for name, html in {
            "blocks left open": "<div>" * 60_000,
            "formatting rebuilt in each paragraph": (
                "".join(f"<b class={i}>" for i in range(20_000)) + "<p>x" * 20_000
            ),
            "a tag full of attributes": (
                f"<p {' '.join(f'a{i:x}' for i in range(200_000))}>x</p>"
            ),
            "quoted attributes": (
                "<p " + "".join(f"a{i:x}='<'" for i in range(200_000)) + ">x</p>"
            ),
            "an end tag full of attributes": (
                f"<p>x</p {' '.join(f'a{i:x}' for i in range(200_000))}>"
            ),
            "tags with no end": "<a" * 60_000,
            "an attribute, then tags with no end": "<a b" + "<a" * 60_000,
            "tags whose quote never closes": "<a b='\"" * 300_001,
            "attributes behind a comment": large(f'<!--<a b="--><p {crowd}>">'),
            "attributes behind a quote": large(f"<p a\"b=' {crowd} '>"),
            "ampersands": "&amp;" * 1_200_000,
            "no-break spaces": "\xa0" * 1_200_000,
            "no-break spaces in a long text": ("\xa0" + "x" * 50) * 200_000,
            "end tags of what is not open": "<div>" * 60_000 + "</p>" * 60_000,
            "tags no one knows": "".join(f"<x{i}>" for i in range(150_000)),
            "no-break spaces in a value": (
                f"<p><b class='{'\xa0' * 60_000}'>{'<div>x</div>' * 150}"
            ),
        }.items():
            with self.subTest(shape=name), deadline(SECONDS):
                sanitize_mail_html(html)

    def test_a_tag_left_open_is_not_written_at_every_block(self):
        few, many = f"<b class='{'x' * 100_000}'>", f"<b class='{'x' * 1_000}'>"
        quotes = f"<b class='{'"' * 60_000}'>"
        for tags, block in (
            (few * 3, "<p>x"),
            (many * 500, "<p>x"),
            (few * 3, "<div>x</div>"),
            (many * 200, "<div>x</div>"),
            (many * 200, "<li>x</li>"),
            (quotes, "<div>x</div>"),
        ):
            with self.subTest(tags=len(tags), block=block):
                html = f"<p>{tags}{block * 400}"

                self.assertLess(len(sanitize_mail_html(html)), 40_000_000)

    def test_a_style_full_of_spaces_is_scanned_once(self):
        style = f"background:image-set('{' ' * 2_000}x"

        with deadline(SECONDS):
            self.assertFalse(has_remote_images(f'<p style="{style}">Hello</p>'))


class LargeHtmlTests(SimpleTestCase):
    def test_a_long_report_keeps_its_layout(self):
        row = '<tr><td style="color:red" align="right">1 &lt; 2</td><td>é &amp; b</td></tr>'
        html = sanitize_mail_html(f"<table>{row * 4000}</table>")

        self.assertEqual(html.count('<td style="color:red" align="right">'), 4000)
        self.assertEqual(html.count("1 &lt; 2"), 4000)
        self.assertEqual(html.count("é &amp; b"), 4000)

    def test_it_is_cleaned_like_a_small_one(self):
        for html in (
            '<p>See <a href="https://e.com/?a=1&amp;b=2">this</a></p>',
            '<p onclick="x()">a<script>alert(1)</script><style>p{}</style>b</p>',
            "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>",
            '<a href="javascript:alert(1)">x</a>',
            "<!--[if mso]><b>no</b><![endif]--><o:p>kept</o:p><font>text</font>",
            '<img src="cid:logo@e.com" alt="a &quot;b&quot;" onerror="x()">',
            "<ul><li>one<li>two</ul><p>three<br>four<p>five",
        ):
            with self.subTest(html=html):
                self.assertTrue(
                    sanitize_mail_html(large(html)).endswith(sanitize_mail_html(html))
                )

    def test_a_report_in_bold_keeps_it_and_its_links(self):
        row = '<tr><td><a href="https://e.com/1">1</a></td></tr>'
        html = sanitize_mail_html(
            f'<b class="report"><table>{row * 20_000}</table></b>'
        )

        self.assertIn('<b class="report">', html)
        self.assertEqual(html.count('<a href="https://e.com/1"'), 20_000)

    def test_a_long_text_is_the_same_once_cleaned(self):
        for text in ("a &amp; b " * 5_000, "x&amp;" * 9_000, "\u00e9" * 20_000):
            for wrap in (str, large):
                with self.subTest(text=text[:9], wrap=wrap.__name__):
                    html = sanitize_mail_html(wrap(f"<p>{text}</p>"))

                    self.assertTrue(html.endswith(f"<p>{text}</p>"))

    def test_nothing_shows_in_a_text_that_holds_no_tag(self):
        for tag in ("textarea", "title", "xmp"):
            with self.subTest(tag=tag):
                html = sanitize_mail_html(f"<{tag}>{'x' * 5000}</{tag}>")

                self.assertEqual(html, "x" * 5000)

    def test_the_end_of_the_body_is_kept(self):
        deep = f"{'<div>' * 260}deep{'</div>' * 260}"
        for name, html in {
            "nested too deep": deep,
            "after more unknown tags than a log holds": f"{'<o:p></o:p>' * 200}{deep}",
            "nested in unknown tags": "<x-y>x" * 300,
            "a long paragraph": f"<p>{'word ' * 400_000}</p>",
            "a long text with places to break it": f"<p>{'word<wbr>' * 3000}</p>",
            "too big": f"<p>{'word ' * 2_100_000}</p>",
        }.items():
            with self.subTest(name):
                html = sanitize_mail_html(large(f"{html}<p>END</p>"))

                self.assertRegex(html, "<p>END</p>(</div>)*$")

    def test_a_long_exchange_keeps_each_reply_with_its_layout(self):
        reply = (
            '<div class="quote"><div>Someone wrote:</div><blockquote><div>'
            "<p>Reply {n}</p><table><tr><td>a</td><td>b</td></tr></table>"
            '<ul><li><a href="https://e.com/{n}">link</a></li></ul>'
        )
        replies = "".join(reply.format(n=n) for n in range(300))

        html = sanitize_mail_html(
            large(f"{replies}{'</div></blockquote></div>' * 300}<p>Bye</p>")
        )

        self.assertEqual(
            re.findall(r"<p>Reply (\d+)</p>", html), [str(n) for n in range(300)]
        )
        for tag in ("blockquote", 'div class="quote"', "ul", 'a href="https://e.com/'):
            with self.subTest(tag=tag):
                self.assertEqual(html.count(f"<{tag}"), 300)
        self.assertTrue(html.endswith("<p>Bye</p>"))

    def test_a_picture_in_the_body_is_kept_whole(self):
        src = "https://e.com/" + "QUJD" * 50_000
        for wrap in (str, large):
            with self.subTest(wrap=wrap.__name__):
                html = sanitize_mail_html(wrap(f'<img alt="1 < 2" src="{src}">'))

                self.assertIn(f'src="{src}"', html)
                self.assertRegex(html, 'alt="1 (<|&lt;) 2"')

    def test_a_long_tag_with_stray_quotes_keeps_its_link(self):
        url = "https://e.com/?" + "&amp;".join(f"p{i}={i}" for i in range(80))
        tag = f"""<a style="font-family:"Arial"" class='a "b"' title=x href="{url}">"""

        html = sanitize_mail_html(f"{tag}x</a>")

        self.assertIn(f'href="{url}"', html)
        self.assertIn('class="a &quot;b&quot;"', html)
        self.assertIn('title="x"', html)

    def test_an_xml_declaration_does_not_lose_the_body(self):
        html = '<?xml version="1.0" encoding="iso-8859-1"?>' + large("<p>été</p>")

        self.assertTrue(sanitize_mail_html(html).endswith("<p>été</p>"))

    def test_a_body_past_the_limit_is_cut_there(self):
        with patch.object(html_bounds, "MOST_TAGS", 5000):
            html = sanitize_mail_html("<p>kept</p>" * 2000 + "<p>cut</p>" * 2000)

        self.assertIn("kept", html)
        self.assertIn("cut", html)
        self.assertLess(html.count("cut"), 501)

    def test_nothing_but_comments_is_an_empty_body(self):
        self.assertEqual(sanitize_mail_html("<!---->" * 4000), "")


class SyncTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bob", "bob@example.com", "pw")
        self.account = MailAccount.objects.create(
            owner=self.user,
            email="bob@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="bob@example.com",
        )
        self.folder = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )

    def test_a_message_is_read_before_the_write_lock_is_taken(self):
        server = FakeImapServer()
        server.mailbox("INBOX")
        server.deliver(
            "INBOX",
            raw=raw_message(body="<p>Hi</p>", Content_Type="text/html; charset=utf-8"),
        )
        opened = []
        clean = imap_parse.nh3.clean

        def spy(html, **options):
            opened.append(len(connection.savepoint_ids))
            return clean(html, **options)

        outside = len(connection.savepoint_ids)
        with fake_imap(server), patch.object(imap_parse.nh3, "clean", spy):
            sync_folder_messages(self.account, self.folder)

        self.assertEqual(opened, [outside])
        self.assertIn("<p>Hi</p>", MailMessage.objects.get().body_html)
