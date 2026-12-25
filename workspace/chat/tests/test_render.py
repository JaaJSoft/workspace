from unittest.mock import patch

from django.test import TestCase
from pygments.lexers import guess_lexer

from workspace.chat.services.rendering import (
    GUESS_LEXER_SAMPLE_CHARS,
    render_message_body,
)


class RenderMessageBodyTest(TestCase):
    """Unit tests for markdown rendering."""

    def test_bold_and_italic(self):
        html = render_message_body("**bold** and *italic*")
        self.assertIn("<strong>bold</strong>", html)
        self.assertIn("<em>italic</em>", html)

    def test_a_bare_url_keeps_the_parenthesis_it_opened(self):
        url = "https://en.wikipedia.org/wiki/Python_(programming_language)"
        self.assertIn(f'href="{url}"', render_message_body(f"see {url}"))

    def test_strikethrough(self):
        html = render_message_body("~~deleted~~")
        self.assertIn("<del>deleted</del>", html)

    def test_inline_code(self):
        html = render_message_body("use `print()`")
        self.assertIn('class="code-inline"', html)
        self.assertIn("print()", html)

    def test_fenced_code_block_with_language(self):
        html = render_message_body("```python\nprint('hi')\n```")
        self.assertIn('class="code-block"', html)
        self.assertIn('data-lang="python"', html)
        self.assertIn("<span", html)

    def test_fenced_code_block_without_language(self):
        html = render_message_body("```\nfoo = 1\n```")
        self.assertIn('class="code-block"', html)

    def test_a_long_block_without_language_is_guessed_from_its_start(self):
        code = "def f():\n    return 1\n" * 2000
        with patch(
            "workspace.chat.services.rendering.guess_lexer", wraps=guess_lexer
        ) as guess:
            html = render_message_body(f"```\n{code}```")
        [(sample,), _kwargs] = guess.call_args
        self.assertEqual(sample, code[:GUESS_LEXER_SAMPLE_CHARS])
        # The whole block is still rendered, not only the sample.
        self.assertEqual(html.count("return"), 2000)

    def test_a_mermaid_block_is_handed_to_the_page_to_draw(self):
        html = render_message_body("```mermaid\nflowchart TD\n  A --> B\n```")
        self.assertIn("<mermaid-diagram><pre", html)
        self.assertIn("</pre></mermaid-diagram>", html)
        # The source rides inside as the code block it would have been.
        self.assertIn('data-lang="mermaid"', html)
        self.assertIn("A --&gt; B", html)

    def test_a_mermaid_block_is_recognised_whatever_its_case(self):
        html = render_message_body('```Mermaid\npie\n  "a" : 1\n```')
        self.assertIn("<mermaid-diagram>", html)

    def test_markup_in_a_mermaid_block_stays_escaped(self):
        html = render_message_body(
            '```mermaid\nflowchart TD\n  A["<img src=x onerror=alert(1)>"]\n```'
        )
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img", html)

    def test_a_block_of_another_language_is_no_diagram(self):
        html = render_message_body("```python\nprint('hi')\n```")
        self.assertNotIn("mermaid-diagram", html)

    def test_unordered_list(self):
        html = render_message_body("- one\n- two\n- three")
        self.assertIn("<ul>", html)
        self.assertIn("<li>", html)

    def test_ordered_list(self):
        html = render_message_body("1. one\n2. two")
        self.assertIn("<ol>", html)

    def test_table(self):
        md = "| A | B |\n|---|---|\n| 1 | 2 |"
        html = render_message_body(md)
        self.assertIn("<table>", html)
        self.assertIn("<th>", html)
        self.assertIn("<td>", html)

    def test_task_list(self):
        html = render_message_body("- [x] done\n- [ ] todo")
        self.assertIn('type="checkbox"', html)

    def test_single_newline_becomes_a_line_break(self):
        html = render_message_body("line one\nline two")
        self.assertIn("<br />", html)
        self.assertNotIn("line one\nline two", html)

    def test_blank_line_still_starts_a_new_paragraph(self):
        html = render_message_body("para one\n\npara two")
        self.assertIn("<p>para one</p>", html)
        self.assertIn("<p>para two</p>", html)
        self.assertNotIn("<br />", html)

    def test_trailing_backslash_stays_visible(self):
        # Markdown's backslash hard-break would swallow the character. In a
        # chat that loses a line of a pasted shell command, so the newline
        # alone carries the break and the backslash renders as typed.
        html = render_message_body("docker run -it \\\n  ubuntu bash")
        self.assertIn("docker run -it \\<br />", html)

    def test_blockquote(self):
        html = render_message_body("> quote")
        self.assertIn("<blockquote>", html)

    def test_autolink(self):
        html = render_message_body("Visit https://example.com")
        self.assertIn('<a href="https://example.com"', html)

    def test_xss_escaped(self):
        html = render_message_body('<script>alert("xss")</script>')
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_escaping_convention_the_search_highlighter_relies_on(self):
        # The chat search panel feeds this HTML to highlightMatch() with
        # `escape: false` and matches the raw term the user typed against it,
        # so it escapes that term the same way the renderer escapes the body:
        # `&<>"` become entities, `'` stays literal. A change here silently
        # stops search terms holding those characters from highlighting.
        html = render_message_body("""don't say "hi" & <b>""")
        self.assertIn("don't", html)
        self.assertIn("&quot;hi&quot;", html)
        self.assertIn("&amp;", html)
        self.assertIn("&lt;b&gt;", html)

    def test_mentions_preserved(self):
        html = render_message_body("hello @alice", mention_map={"alice": 42})
        self.assertIn('class="mention-badge"', html)
        self.assertIn("@alice", html)

    def test_dotted_username_mention(self):
        html = render_message_body(
            "hello @jean.dupont", mention_map={"jean.dupont": 42}
        )
        self.assertIn('data-user-id="42"', html)
        self.assertIn(">@jean.dupont</span>", html)

    def test_hyphenated_username_mention(self):
        html = render_message_body(
            "hello @marie-claire", mention_map={"marie-claire": 7}
        )
        self.assertIn(">@marie-claire</span>", html)

    def test_dotted_mention_survives_markdown(self):
        """The placeholder must not be eaten by emphasis or autolinking."""
        html = render_message_body(
            "**bold** and @lucia.bonet.4771 here", mention_map={"lucia.bonet.4771": 3}
        )
        self.assertIn("<strong>bold</strong>", html)
        self.assertIn(">@lucia.bonet.4771</span>", html)

    def test_longest_known_username_wins(self):
        html = render_message_body(
            "hello @alice.bob", mention_map={"alice": 1, "alice.bob": 2}
        )
        self.assertIn('data-user-id="2"', html)
        self.assertNotIn('data-user-id="1"', html)

    def test_everyone_still_renders(self):
        html = render_message_body("hello @everyone", mention_map={"everyone": None})
        self.assertIn("mention-everyone", html)
