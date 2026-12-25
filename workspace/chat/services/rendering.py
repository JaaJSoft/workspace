import mistune
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name, guess_lexer
from pygments.util import ClassNotFound

from workspace.common.markdown import balanced_url
from workspace.common.services.mentions import mention_badge, substitute_mentions
from workspace.projects.services.reference_links import (
    link_references,
    reachable_references,
)

# guess_lexer runs the analysis of every lexer over the text it is handed: the
# start of a block names its language as well as the whole of it, at a bounded cost.
GUESS_LEXER_SAMPLE_CHARS = 2000

# The language of a code block the page draws as a diagram.
DIAGRAM_LANGUAGE = "mermaid"


class _ChatRenderer(mistune.HTMLRenderer):
    """Markdown renderer with Pygments syntax highlighting for code blocks."""

    _formatter = HtmlFormatter(nowrap=True)

    def block_code(self, code, info=None):
        lang = None
        if info:
            lang = info.strip().split()[0]
        try:
            if lang:
                lexer = get_lexer_by_name(lang)
            else:
                lexer = guess_lexer(code[:GUESS_LEXER_SAMPLE_CHARS])
        except ClassNotFound:
            lexer = TextLexer()

        highlighted = highlight(code, lexer, self._formatter)
        lang_attr = f' data-lang="{mistune.escape(lang)}"' if lang else ""
        block = f'<pre class="code-block"{lang_attr}><code>{highlighted}</code></pre>'
        if lang and lang.lower() == DIAGRAM_LANGUAGE:
            # The page draws it; the block stays what a reader without the
            # renderer gets, and what the API returns.
            block = f"<mermaid-diagram>{block}</mermaid-diagram>"
        return f"{block}\n"

    def codespan(self, text):
        return f'<code class="code-inline">{mistune.escape(text)}</code>'

    def image(self, alt, url, title=None):
        # Strip AI-generated <img> tags - real images come through attachments.
        return f"({mistune.escape(alt)})" if alt else ""


MARKDOWN_PLUGINS = ("strikethrough", balanced_url, "table", "task_lists")

# Markdown renderer configured for chat with syntax highlighting. hard_wrap is
# what makes a Shift+Enter survive: markdown's soft break would collapse it into
# a space, which nobody expects from a chat composer.
_markdown = mistune.create_markdown(
    renderer=_ChatRenderer(escape=True),
    plugins=MARKDOWN_PLUGINS,
    hard_wrap=True,
)


_MENTION_PREFIX = "MNTN__"
_MENTION_SUFFIX = "__MNTN"


def render_message_body(body, mention_map=None):
    """Render markdown body to HTML suitable for chat messages.

    If mention_map is provided (dict of username -> user_id), @username tokens
    matching those usernames are rendered as mention badges with hover cards.
    Mentions are replaced with placeholders in raw text before markdown rendering
    to avoid corrupting URLs or code blocks.
    """
    if mention_map:
        placeholders = {}
        known = dict(mention_map)
        known.setdefault("everyone", None)

        def _placeholder(username, user_id):
            key = f"{_MENTION_PREFIX}{username}{_MENTION_SUFFIX}"
            placeholders[key] = mention_badge(username, user_id)
            return key

        body = substitute_mentions(body, known, _placeholder)
        html = _markdown(body)
        for key, badge in placeholders.items():
            html = html.replace(key, badge)
        return html

    return _markdown(body)


def with_reader_html(messages, reader):
    """Set ``reader_html`` on each of *messages*: its stored HTML with the task
    references *reader* can open linked, all resolved in one query.

    ``body_html`` is stored once for every member, so the links, which depend
    on who reads, are added on the way out and never written back.
    """
    reachable = reachable_references(reader, [message.body for message in messages])
    for message in messages:
        message.reader_html = link_references(message.body_html, reachable)
    return messages
