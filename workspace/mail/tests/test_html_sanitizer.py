"""A message's HTML costs a bounded time and memory, whatever its shape."""

import math
import re
import time
import tracemalloc
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TestCase

from workspace.common.tests.deadline import deadline
from workspace.mail.models import (
    MailAccount,
    MailAttachment,
    MailFolder,
    MailMessage,
)
from workspace.mail.services import html_sanitizer, imap_parse
from workspace.mail.services.html_sanitizer import sanitize_mail_html
from workspace.mail.services.imap_sync import sync_folder_messages
from workspace.mail.services.inline_images import InlineImages
from workspace.mail.services.remote_images import has_remote_images
from workspace.mail.tests.imap_fake import FakeImapServer, fake_imap, raw_message

User = get_user_model()

# Tells a loop without end from a slow machine: the longest shape takes ten
# seconds of processor time by itself, more when other tests share the machine.
SECONDS = 30

# The same for what is cleaned in place, which is promised to take one second.
SECONDS_IN_PLACE = 4


def large(html):
    """*html* after enough rows for the body to count as a large one."""
    row = "<tr><td>x</td></tr>"
    rows = row * math.isqrt(html_sanitizer.IN_PLACE_COST // len(row))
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
            with (
                self.subTest(shape=name),
                patch.object(html_sanitizer, "SECONDS", 1),
                deadline(SECONDS),
            ):
                sanitize_mail_html(html)

    def test_what_is_cleaned_in_place_is_too_small_to_last(self):
        room = html_sanitizer.IN_PLACE_LENGTH
        attributes = " ".join(f"a{i:x}" for i in range(room // 7))
        tags = 1_100
        for name, html in {
            "a tag full of attributes": f"<p {attributes}>x</p>",
            "ampersands": "&amp;" * (room // 5),
            "ampersands on their own": "&" * room,
            "no-break spaces": "\xa0" * room,
            "no-break spaces in one value": f"<p class='{'\xa0' * (room - 20)}'>x",
            "blocks left open": "<div>" * 2_400,
            "bare tags written again in each block": (
                f"<p>{''.join(f'<b a{i:x}>' for i in range(tags))}{'<p>x' * tags}"
            ),
        }.items():
            with (
                self.subTest(shape=name),
                patch.object(html_sanitizer, "_clean_apart") as apart,
            ):
                spent = -time.thread_time()
                cleaned = sanitize_mail_html(html)
                spent += time.thread_time()

                apart.assert_not_called()
                self.assertLess(spent, SECONDS_IN_PLACE)
                self.assertLess(len(cleaned), html_sanitizer.MOST_OUTPUT)

    def test_a_value_written_again_in_each_block_is_not_cleaned_in_place(self):
        # Every character html5ever is slow to write, not the no-break space alone.
        for character in ("\xa0", "&", "&nbsp;", "\xab", "x"):
            value = character * (90_000 // len(character))
            html = f"<p><b class='{value}'>{'<div>x</div>' * 150}"
            with (
                self.subTest(character=character),
                patch.object(
                    html_sanitizer, "_clean_apart", return_value=("apart", set())
                ),
            ):
                spent = -time.thread_time()
                cleaned = sanitize_mail_html(html)
                spent += time.thread_time()

                self.assertEqual(cleaned, "apart")
                self.assertLess(spent, SECONDS_IN_PLACE)

    def test_a_small_body_that_grows_past_the_limits_is_stored_as_its_text(self):
        for character in ("\xa0", "&"):
            html = f"<p>Start<b class='{character * 95_000}'>{'<div>x</div>' * 150}End"
            with (
                self.subTest(character=character),
                patch.object(html_sanitizer, "SECONDS", 1),
                self.assertLogs(html_sanitizer.logger, "WARNING"),
            ):
                cleaned = sanitize_mail_html(html)

                self.assertIn("Start", cleaned)
                self.assertIn("End", cleaned)
                self.assertLess(len(cleaned), 1_000)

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

        # The string is left open: a browser closes it, and asks for the image.
        with deadline(SECONDS):
            self.assertTrue(has_remote_images(f'<p style="{style}">Hello</p>'))


class SmallHtmlTests(SimpleTestCase):
    def test_an_ordinary_message_is_cleaned_in_place(self):
        body = (
            '<p>Prix\xa0: 10&nbsp;\u20ac &amp; port <a href="https://e.com/?a=1&amp;b=2">'
            "voir</a></p>"
        )
        # A bold left open, which nh3 writes again in each paragraph.
        repeated = f'<p><b style="color:red">{"<p>x&nbsp;y</p>" * 200}'
        with patch.object(html_sanitizer, "_clean_apart") as apart:
            cleaned = sanitize_mail_html(body)
            opened = sanitize_mail_html(repeated)

            apart.assert_not_called()
        self.assertEqual(
            cleaned,
            '<p>Prix&nbsp;: 10&nbsp;\u20ac &amp; port <a href="https://e.com/?a=1&amp;b=2"'
            ' target="_blank" rel="noopener noreferrer">voir</a></p>',
        )
        self.assertEqual(opened.count('<b style="color:red">x&nbsp;y</b>'), 200)


class LargeHtmlTests(SimpleTestCase):
    """A large body that is not hostile reads as a small one does."""

    def test_a_long_report_keeps_its_layout(self):
        row = '<tr><td style="color:red" align="right">1 &lt; 2</td><td>é &amp; b</td></tr>'
        html = sanitize_mail_html(f"<table>{row * 20_000}</table>")

        self.assertEqual(html.count('<td style="color:red" align="right">'), 20_000)
        self.assertEqual(html.count("1 &lt; 2"), 20_000)
        self.assertEqual(html.count("é &amp; b"), 20_000)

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

    def test_a_long_exchange_keeps_each_reply_with_its_layout(self):
        replies = "".join(
            f'<blockquote><p>Reply {n}</p><a href="https://e.com/{n}">link</a>'
            for n in range(300)
        )

        html = sanitize_mail_html(large(f"{replies}{'</blockquote>' * 300}<p>Bye</p>"))

        self.assertEqual(
            re.findall(r"<p>Reply (\d+)</p>", html), [str(n) for n in range(300)]
        )
        self.assertEqual(html.count("<blockquote>"), 300)
        self.assertTrue(html.endswith("<p>Bye</p>"))

    def test_a_picture_in_the_body_is_kept_whole(self):
        src = "https://e.com/" + "QUJD" * 50_000

        self.assertIn(f'src="{src}"', sanitize_mail_html(f'<img src="{src}">'))

    def test_its_pictures_are_found_and_resolved(self):
        logo = MailAttachment(content_id="logo@e.com", content_type="image/png")
        body = '<img src="cid:logo@e.com"><img src="cid:other@e.com">'
        for wrap in (str, large):
            with self.subTest(wrap=wrap.__name__):
                kept, resolved = InlineImages([logo]), InlineImages([logo])

                as_stored = sanitize_mail_html(wrap(body), kept)
                as_shown = sanitize_mail_html(wrap(body), resolved, resolve=True)

                self.assertTrue(as_stored.endswith(body))
                self.assertTrue(
                    as_shown.endswith(
                        f'<img src="{resolved.sources["logo@e.com"]}"><img>'
                    )
                )
                self.assertEqual(kept.embedded, {logo.uuid})
                self.assertEqual(resolved.embedded, {logo.uuid})


class TextInsteadTests(SimpleTestCase):
    """A body that takes too much to clean is shown as its text."""

    def _reduced(self, html):
        with (
            patch.object(html_sanitizer, "SECONDS", 0),
            self.assertLogs(html_sanitizer.logger, "WARNING"),
        ):
            return sanitize_mail_html(large(html)).partition("Start")[2]

    def test_no_word_is_lost_and_no_markup_is_kept(self):
        text = self._reduced(
            "<p>Start</p><style>p{color:red}</style><p>1 &lt; 2 &amp; <b>b</b>old</p>"
            "<script>alert(1)</script>&lt;script&gt;alert(2)&lt;/script&gt;<p>End"
        )

        self.assertEqual(
            text.replace("\n", " ").split(),
            "1 &lt; 2 &amp; bold &lt;script&gt;alert(2)&lt;/script&gt; End</div>".split(),
        )

    def test_what_only_looks_like_a_tag_is_text(self):
        text = self._reduced("<p>Start</p>Use 1 < 2, 3<4 and <3<p>End</p><")

        self.assertEqual(
            text.split(), "Use 1 &lt; 2, 3&lt;4 and &lt;3 End &lt;</div>".split()
        )

    def test_a_script_is_hidden_to_its_end(self):
        for script in ("if (a<b) steal('<p>x</p>')", "if(a<b){}", "/* <style> */"):
            with self.subTest(script=script):
                text = self._reduced(f"Start<script>{script}</script>End")

                self.assertEqual(text, "End</div>")

    def test_a_comment_is_hidden_to_its_end(self):
        text = self._reduced(
            "Start<!--[if mso]><p>Outlook only</p><![endif]--><!-- a > b -->End"
        )

        self.assertEqual(text, "End</div>")

    def test_a_quoted_value_does_not_end_its_tag(self):
        self.assertEqual(self._reduced("Start<b title='a > b'>End"), "End</div>")

    def test_a_reference_too_long_to_be_a_number_is_no_character(self):
        reference = f"&#{'1' * 5_000};"

        self.assertEqual(
            self._reduced(f"Start{reference}<a title='{reference}'>End"),
            "\ufffdEnd</div>",
        )

    def test_a_body_full_of_tags_is_read_without_holding_them_all(self):
        html = "<div></div>" * 400_000 + "End"

        tracemalloc.start()
        try:
            html_sanitizer._as_text(html)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

        self.assertLess(peak, 30_000_000)

    def test_a_body_too_long_to_read_is_cut_where_the_time_ran_out(self):
        for piece in ("<b>", "</b>", "<b class=x>", "<!>", "<!---->", "<?>", "<!x>"):
            with (
                self.subTest(piece=piece),
                patch.object(html_sanitizer, "TEXT_SECONDS", 0.2),
            ):
                spent = -time.thread_time()
                text = html_sanitizer._as_text(f"Start{piece * 3_000_000}End")
                spent += time.thread_time()

                self.assertIn("Start", text)
                self.assertNotIn("End", text)
                self.assertLess(spent, 1)

    def test_a_tag_that_never_ends_costs_the_rest_alone(self):
        self.assertIn("seen", self._reduced("Start seen <a href='" + "x" * 1000))

    def test_what_fills_the_memory_does_not_take_the_worker_with_it(self):
        html = f"<p>Start<b class='{'x' * 500_000}'>{'<div>x</div>' * 5_000}End"

        with (
            deadline(SECONDS * 2),
            self.assertLogs(html_sanitizer.logger, "WARNING"),
        ):
            cleaned = sanitize_mail_html(html)

        self.assertIn("Start", cleaned)
        self.assertIn("End", cleaned)
        self.assertLess(len(cleaned), len(html))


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

        def spy(html, inline_images):
            opened.append(len(connection.savepoint_ids))
            return sanitize_mail_html(html, inline_images)

        outside = len(connection.savepoint_ids)
        with fake_imap(server), patch.object(imap_parse, "sanitize_mail_html", spy):
            sync_folder_messages(self.account, self.folder)

        self.assertEqual(opened, [outside])
        self.assertIn("<p>Hi</p>", MailMessage.objects.get().body_html)
