"""E2E: a Mermaid code block of a message is drawn in the conversation.

The drawing is the work of the <mermaid-diagram> element and of a renderer
the page loads with the first diagram it meets: a custom element, a dynamic
import and an image decoded by the browser, none of which a unit test
reaches. Pinned here: the block becomes an image and never markup of the
page, its source stays one click away, a block that is no diagram stays the
code it is, the drawing follows the theme, a search result is left alone, and
a drawing keeps to the bubble's border the gap a picture keeps.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

import io
from urllib.parse import unquote

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from playwright.sync_api import expect

from workspace.chat.models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
)
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import PlaywrightTestCase

FLOWCHART = """```mermaid
flowchart LR
    A[Draft] --> B[Review] --> C[Published]
```"""

SEQUENCE = """```mermaid
sequenceDiagram
    participant A as Alice
    participant B as Bob
    participant C as Carol
    A->>B: Hello Bob, how are you today?
    B->>C: Hello Carol, how are you today?
    C-->>A: Hello Alice, how are you today?
```"""

# The theme's primary colour as the page paints it, read off a canvas: another
# way to it than the element's own.
PRIMARY = """
() => {
  const probe = document.createElement('span');
  probe.style.color = 'var(--color-primary)';
  document.body.appendChild(probe);
  const pixel = document.createElement('canvas').getContext('2d');
  pixel.fillStyle = getComputedStyle(probe).color;
  pixel.fillRect(0, 0, 1, 1);
  probe.remove();
  const [r, g, b] = pixel.getImageData(0, 0, 1, 1).data;
  return '#' + [r, g, b].map((n) => n.toString(16).padStart(2, '0')).join('');
}
"""

# A stand-in for the vendored bundle: it draws a plain box and keeps the room
# it was asked to fit.
RECORDING_RENDERER = """
export async function renderDiagram(text, options) {
  window.__roomAsked = options.width;
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20" viewBox="0 0 40 20">'
    + '<rect width="40" height="20" fill="#888888"/></svg>';
  return { svg, width: 40, height: 20 };
}
"""

# How far *inner* stands from each side of the bubble holding it.
GAPS = """
(inner) => {
  const a = inner.getBoundingClientRect();
  const b = inner.closest('.msg-bubble').getBoundingClientRect();
  const round = (n) => Math.round(n);
  return [round(a.left - b.left), round(a.top - b.top), round(b.right - a.right), round(b.bottom - a.bottom)];
}
"""


def _picture():
    buffer = io.BytesIO()
    Image.new("RGB", (480, 270), (88, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


class DiagramTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="drawer", password="pass12345")
        self.peer = self.create_user(username="draw-peer")
        self.conv = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(conversation=self.conv, user=self.user)
        ConversationMember.objects.create(conversation=self.conv, user=self.peer)

    def _message(self, body, author=None):
        return Message.objects.create(
            conversation=self.conv,
            author=author or self.peer,
            body=body,
            body_html=render_message_body(body),
        )

    def _open(self):
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/chat/{self.conv.uuid}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _diagram(self, message):
        return self.page.locator(f"#msg-{message.uuid} mermaid-diagram")

    def _drawn(self, message):
        """The image of *message*'s diagram, once the browser has decoded it."""
        image = self._diagram(message).locator("img")
        expect(image).to_be_visible()
        self.page.wait_for_function(
            "(img) => img.complete && img.naturalWidth > 0",
            arg=image.element_handle(),
        )
        return image

    def test_a_mermaid_block_is_drawn_as_an_image(self):
        message = self._message(f"The life of a note:\n\n{FLOWCHART}")
        self._open()

        image = self._drawn(message)
        self.assertTrue(image.get_attribute("src").startswith("data:image/svg+xml"))
        source = self._diagram(message).locator("pre")
        expect(source).to_be_hidden()
        # A reader who cannot see the drawing is read its source in its place.
        described_by = image.get_attribute("aria-describedby")
        self.assertTrue(described_by)
        self.assertEqual(described_by, source.get_attribute("id"))
        # The text around the block is still the message.
        expect(self.page.locator(f"#msg-{message.uuid}")).to_contain_text(
            "The life of a note:"
        )

    def test_markup_in_a_label_never_reaches_the_page(self):
        # Diagram text is anyone's: it must never become an element of the
        # page, where its handler would run with the reader's session.
        message = self._message(
            "```mermaid\n"
            "flowchart LR\n"
            "    A[\"<img src=x onerror='window.__drawn_markup = 1'>\"] --> B\n"
            "```"
        )
        self._open()

        self._drawn(message)
        self.assertIsNone(self.page.evaluate("window.__drawn_markup ?? null"))
        # Nothing but the picture and the icon of the button: no svg of the
        # drawing itself in the page.
        expect(self._diagram(message).locator("img")).to_have_count(1)
        expect(self._diagram(message).locator("svg:not(button svg)")).to_have_count(0)

    def test_the_button_swaps_the_drawing_for_its_source_and_back(self):
        message = self._message(FLOWCHART)
        self._open()
        self._drawn(message)
        diagram = self._diagram(message)

        diagram.hover()
        diagram.locator("button").click()
        expect(diagram.locator("pre")).to_be_visible()
        expect(diagram.locator("pre")).to_contain_text("flowchart LR")
        expect(diagram.locator("img")).to_be_hidden()

        diagram.locator("button").click()
        expect(diagram.locator("img")).to_be_visible()
        expect(diagram.locator("pre")).to_be_hidden()

    def test_a_block_that_is_no_diagram_stays_code_and_says_why(self):
        message = self._message("```mermaid\nflowchart TD\n    A -->\n```")
        self._open()

        diagram = self._diagram(message)
        expect(diagram.locator("p")).to_contain_text("could not be drawn")
        expect(diagram.locator("pre")).to_be_visible()
        expect(diagram.locator("img")).to_be_hidden()
        expect(diagram.locator("button")).to_be_hidden()

    def test_a_drawing_follows_the_theme_without_a_reload(self):
        message = self._message(FLOWCHART)
        self._open()
        image = self._drawn(message)
        light = image.get_attribute("src")
        self.assertIn(self.page.evaluate(PRIMARY), unquote(light))

        self.page.evaluate(
            "document.documentElement.setAttribute('data-theme', 'dark')"
        )
        self.page.wait_for_function(
            "([img, before]) => img.src !== before",
            arg=[image.element_handle(), light],
        )
        dark = self._drawn(message).get_attribute("src")
        self.assertIn(self.page.evaluate(PRIMARY), unquote(dark))

    def test_a_drawing_is_laid_out_for_the_room_inside_its_card(self):
        # Asked to fit more than the card holds, a drawing would be laid out
        # too wide and scaled down afterwards. No diagram lands on the room to
        # the pixel, so a renderer standing in for Mermaid says what it was
        # asked.
        message = self._message(FLOWCHART)
        self.page.route(
            "**/vendor/mermaid/mermaid-diagram.js*",
            lambda route: route.fulfill(
                status=200, content_type="text/javascript", body=RECORDING_RENDERER
            ),
        )
        self._open()

        image = self._drawn(message)
        inside = image.evaluate(
            """(img) => {
              const frame = getComputedStyle(img.parentElement);
              const widest = parseFloat(getComputedStyle(img.closest('.msg-body')).maxWidth);
              return widest - parseFloat(frame.paddingLeft) - parseFloat(frame.paddingRight)
                - parseFloat(frame.borderLeftWidth) - parseFloat(frame.borderRightWidth);
            }"""
        )
        self.assertEqual(self.page.evaluate("window.__roomAsked"), inside)

    def test_a_renderer_that_failed_to_download_is_asked_for_again(self):
        first = self._message(FLOWCHART)
        asked = []

        def unavailable_once(route):
            asked.append(route.request.url)
            if len(asked) == 1:
                route.fulfill(status=503, body="")
            else:
                route.continue_()

        self.page.route("**/vendor/mermaid/mermaid-diagram.js*", unavailable_once)
        self._open()
        diagram = self._diagram(first)
        expect(diagram.locator("p")).to_contain_text("could not be drawn")
        expect(diagram.locator("pre")).to_be_visible()

        # The next diagram to reach the page brings the renderer with it, and
        # the one left as code is drawn too.
        self.page.evaluate(
            """(html) => document.querySelector('#msg-' + html.uuid + ' .msg-body')
                 .insertAdjacentHTML('beforeend', html.diagram)""",
            {
                "uuid": str(first.uuid),
                "diagram": render_message_body(SEQUENCE),
            },
        )
        expect(self._diagram(first)).to_have_count(2)
        for drawing in self._diagram(first).all():
            expect(drawing.locator("img")).to_be_visible()
            expect(drawing.locator("p")).to_have_count(0)
        # Under another address: a browser may answer the first from the
        # failure it kept.
        self.assertEqual(len(asked), 2)
        self.assertNotEqual(asked[0], asked[1])

    def test_a_search_result_keeps_the_block_as_text(self):
        # A result is three clamped lines: a drawing there would be cut.
        self._message(f"needle\n\n{FLOWCHART}")
        self._open()
        expect(self.page.locator(".chat-rich-input")).to_be_focused()

        self.page.keyboard.press("Control+f")
        # The panel exists twice, one copy per breakpoint.
        search = self.page.locator("input[data-search-input]:visible")
        with self.page.expect_response(
            lambda r: "/messages?" in r.url and "q=" in r.url
        ):
            search.fill("needle")
        result = self.page.locator("[data-no-diagrams]:visible").first
        expect(result).to_contain_text("flowchart LR")
        expect(result.locator("img")).to_have_count(0)

    def test_a_drawing_keeps_to_the_bubble_the_gap_a_picture_keeps(self):
        # The stylesheet takes the margins off the first and last element of
        # a message: a drawing alone in its bubble would stand closer to the
        # top and bottom borders than to the sides.
        drawn = self._message(FLOWCHART)
        pictured = self._message("")
        attachment = MessageAttachment.objects.create(
            message=pictured,
            file=SimpleUploadedFile("photo.png", _picture(), content_type="image/png"),
            original_name="photo.png",
            mime_type="image/png",
            type="png",
            category="image",
            size=len(_picture()),
        )
        self._open()

        self._drawn(drawn)
        card = self._diagram(drawn).locator("> div")
        preview = self.page.locator(
            f'#msg-{pictured.uuid} file-preview[uuid="{attachment.uuid}"]'
        )
        expect(preview).to_have_attribute("state", "ready")
        picture = preview.locator("img")
        expect(picture).to_be_visible()

        around_picture = picture.evaluate(GAPS)
        # The control: a picture stands as far from each of the four borders.
        self.assertEqual(len(set(around_picture)), 1, around_picture)
        self.assertEqual(card.evaluate(GAPS), around_picture)
