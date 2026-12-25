import io

import cairosvg
from django.test import SimpleTestCase
from PIL import Image

from workspace.ai.services.drawing import (
    DISPLAY_SIDE,
    MAX_SOURCE_CHARS,
    DrawingError,
    prepare_drawing,
)
from workspace.common.svg import parse_svg, view_box

NS = 'xmlns="http://www.w3.org/2000/svg"'
SQUARE = '<rect x="10" y="10" width="30" height="30" fill="navy"/>'


def _root(drawing):
    return parse_svg(drawing.svg)


class PrepareDrawingTests(SimpleTestCase):
    def test_a_drawing_keeps_what_the_model_drew(self):
        drawing = prepare_drawing(f'<svg {NS} viewBox="0 0 100 50">{SQUARE}</svg>')

        self.assertIn(SQUARE.encode(), drawing.svg)
        self.assertTrue(drawing.svg.endswith(b"</svg>"))

    def _corner_of_stored(self, drawing):
        """The top left pixel of the stored SVG drawn on nothing, as RGBA."""
        png = cairosvg.svg2png(bytestring=drawing.svg, output_width=50)
        return Image.open(io.BytesIO(png)).convert("RGBA").getpixel((0, 0))

    def test_it_is_drawn_on_white_paper(self):
        drawing = prepare_drawing(f'<svg {NS} viewBox="-10 -5 100 50">{SQUARE}</svg>')

        self.assertEqual(self._corner_of_stored(drawing), (255, 255, 255, 255))

    def test_its_own_stylesheet_cannot_take_the_paper_away(self):
        for importance in ("", " !important"):
            rule = "; ".join(
                f"{declaration}{importance}"
                for declaration in (
                    "fill: none",
                    "fill-opacity: 0",
                    "opacity: 0.2",
                    "visibility: hidden",
                    "display: none",
                )
            )
            drawing = prepare_drawing(
                f'<svg {NS} viewBox="0 0 100 50"><style>rect {{ {rule} }}</style>'
                f'<circle cx="50" cy="25" r="9" fill="navy"/></svg>'
            )

            with self.subTest(importance=importance or "normal"):
                self.assertEqual(self._corner_of_stored(drawing), (255, 255, 255, 255))

    def test_it_declares_a_display_size_in_its_proportions(self):
        # Shown at its own size by an <img>: a 24-unit icon would be 24 pixels.
        drawing = prepare_drawing(f'<svg {NS} viewBox="0 0 24 12">{SQUARE}</svg>')

        root = _root(drawing)
        self.assertEqual(root.get("width"), str(DISPLAY_SIDE))
        self.assertEqual(root.get("height"), str(DISPLAY_SIDE // 2))

    def test_a_relative_size_is_replaced(self):
        drawing = prepare_drawing(
            f'<svg {NS} width="100%" height="auto" viewBox="0 0 50 100">{SQUARE}</svg>'
        )

        root = _root(drawing)
        self.assertEqual((root.get("width"), root.get("height")), ("512", "1024"))

    def test_a_view_box_is_made_from_a_plain_size(self):
        drawing = prepare_drawing(
            f'<svg {NS} width="200" height="100px">{SQUARE}</svg>'
        )

        self.assertEqual(view_box(_root(drawing)), (0.0, 0.0, 200.0, 100.0))

    def test_sizes_no_number_can_hold_are_refused(self):
        for size in ('width="1e309" height="10"', 'viewBox="0 0 nan 10"'):
            with self.subTest(size), self.assertRaisesRegex(DrawingError, "viewBox"):
                prepare_drawing(f"<svg {NS} {size}>{SQUARE}</svg>")

    def test_a_view_box_too_small_to_draw_is_refused(self):
        # The display size holds (fit_size); cairo refuses to scale that far.
        with self.assertRaisesRegex(DrawingError, "cannot be drawn"):
            prepare_drawing(
                f'<svg {NS} viewBox="0 0 1e-320 2e-320"><rect width="1e-320" '
                'height="2e-320"/></svg>'
            )

    def test_a_view_box_is_made_from_a_size_in_inches(self):
        drawing = prepare_drawing(f'<svg {NS} width="2in" height="1in">{SQUARE}</svg>')

        self.assertEqual(view_box(_root(drawing)), (0.0, 0.0, 192.0, 96.0))

    def test_without_a_view_box_or_a_size_it_is_refused(self):
        with self.assertRaisesRegex(DrawingError, "viewBox"):
            prepare_drawing(f"<svg {NS}>{SQUARE}</svg>")

    def test_the_namespaces_a_model_leaves_out_are_declared(self):
        drawing = prepare_drawing(
            '<svg viewBox="0 0 50 50"><defs><circle id="c" r="9" cx="25" cy="25"/>'
            '</defs><use xlink:href="#c" fill="red"/></svg>'
        )

        root = _root(drawing)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn(b'xmlns:xlink="http://www.w3.org/1999/xlink"', drawing.svg)

    def test_a_code_fence_and_a_prolog_are_dropped(self):
        drawing = prepare_drawing(
            '```svg\n<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
            '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
            f'<svg {NS} viewBox="0 0 50 50">{SQUARE}</svg>\n```'
        )

        self.assertTrue(drawing.svg.startswith(b"<svg "))

    def test_a_drawing_quoted_in_a_comment_is_not_the_drawing(self):
        drawing = prepare_drawing(
            '<!-- <svg viewBox="0 0 1 1"> --><!-- > -->'
            f'<svg {NS} viewBox="0 0 100 50">{SQUARE}</svg>'
        )

        self.assertEqual(view_box(_root(drawing)), (0, 0, 100, 50))
        self.assertNotIn(b"<!--", drawing.svg)

    def test_a_fence_left_open_is_dropped(self):
        drawing = prepare_drawing(
            f'```svg title=x\n<svg {NS} viewBox="0 0 100 50">{SQUARE}</svg>'
        )

        self.assertTrue(drawing.svg.startswith(b"<svg "))

    def test_an_attribute_quoting_a_size_keeps_it(self):
        drawing = prepare_drawing(
            f"<svg {NS} viewBox='0 0 100 50' aria-label='a width=\"5\" > b' "
            f'width="100%">{SQUARE}</svg>'
        )

        self.assertEqual(_root(drawing).get("aria-label"), 'a width="5" > b')

    def test_an_entity_does_not_survive(self):
        with self.assertRaises(DrawingError):
            prepare_drawing(
                '<!DOCTYPE svg [<!ENTITY a "aaaa">]>'
                f'<svg {NS} viewBox="0 0 50 50">{SQUARE}<text>&a;</text></svg>'
            )

    def test_a_document_that_does_not_parse_quotes_the_faulty_line(self):
        # A model given only "line 9, column 35" sent the same document back
        # eight times.
        with self.assertRaises(DrawingError) as caught:
            prepare_drawing(
                f'<svg {NS} viewBox="0 0 50 50">\n  {SQUARE}\n'
                '  <rect x="1" width="5" height="5" x="2"/>\n</svg>'
            )

        self.assertIn("duplicate attribute", str(caught.exception))
        self.assertIn(
            'The line is: <rect x="1" width="5" height="5" x="2"/>',
            str(caught.exception),
        )

    def test_an_empty_drawing_is_refused(self):
        with self.assertRaisesRegex(DrawingError, "empty"):
            prepare_drawing(f'<svg {NS} viewBox="0 0 50 50"/>')

    def test_text_without_an_svg_is_refused(self):
        with self.assertRaisesRegex(DrawingError, "no <svg> element"):
            prepare_drawing("A house with a red roof.")

    def test_a_drawing_where_nothing_shows_is_refused(self):
        outside = '<circle cx="500" cy="500" r="10" fill="black"/>'

        with self.assertRaisesRegex(DrawingError, "Nothing shows"):
            prepare_drawing(f'<svg {NS} viewBox="0 0 50 50">{outside}</svg>')

    def test_a_drawing_past_the_cap_is_refused(self):
        shapes = SQUARE * (MAX_SOURCE_CHARS // len(SQUARE) + 1)

        with self.assertRaisesRegex(DrawingError, "fewer, simpler shapes"):
            prepare_drawing(f'<svg {NS} viewBox="0 0 50 50">{shapes}</svg>')

    def test_the_raster_is_the_drawing_on_white(self):
        drawing = prepare_drawing(
            f'<svg {NS} viewBox="0 0 100 50">'
            '<rect width="50" height="50" fill="#ff0000"/></svg>'
        )

        image = Image.open(io.BytesIO(drawing.png)).convert("RGB")
        self.assertEqual(max(image.size), 1024)
        self.assertEqual(image.getpixel((100, 100)), (255, 0, 0))
        self.assertEqual(image.getpixel((900, 100)), (255, 255, 255))
