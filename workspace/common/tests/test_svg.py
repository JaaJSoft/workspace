import base64
import importlib.util
import io
import tempfile
import time
import zlib
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase
from PIL import Image

from workspace.common.svg import (
    SvgError,
    fit_size,
    parse_svg,
    plain_length,
    rasterize_svg,
    view_box,
)

NS = 'xmlns="http://www.w3.org/2000/svg"'
_HAS_RLIMITS = importlib.util.find_spec("resource") is not None


def _image(png):
    return Image.open(io.BytesIO(png)).convert("RGB")


class ParseSvgTests(SimpleTestCase):
    def test_reads_an_svg_document(self):
        root = parse_svg(f'<svg {NS} viewBox="0 0 10 20"/>'.encode())

        self.assertEqual(root.get("viewBox"), "0 0 10 20")

    def test_refuses_what_is_not_xml(self):
        with self.assertRaisesRegex(SvgError, "not well-formed"):
            parse_svg(b"<svg><rect></svg>")

    def test_refuses_an_entity_declaration(self):
        laughs = (
            '<!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
            f"<svg {NS}><text>&b;</text></svg>"
        )

        with self.assertRaisesRegex(SvgError, "entities"):
            parse_svg(laughs.encode())

    def test_refuses_an_external_entity(self):
        external = (
            '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            f"<svg {NS}><text>&x;</text></svg>"
        )

        with self.assertRaises(SvgError):
            parse_svg(external.encode())

    def test_an_encoding_expat_cannot_read_is_refused(self):
        for encoding in ("UTF-32", "x-unknown-charset"):
            svg = f'<?xml version="1.0" encoding="{encoding}"?><svg {NS}/>'
            with self.subTest(encoding), self.assertRaisesRegex(SvgError, "encoding"):
                parse_svg(svg.encode())

    def test_refuses_a_root_outside_the_svg_namespace(self):
        # A browser draws nothing of it through an <img>.
        with self.assertRaisesRegex(SvgError, "namespace"):
            parse_svg(b'<svg viewBox="0 0 10 10"/>')


class LengthTests(SimpleTestCase):
    def test_a_plain_length_is_a_number(self):
        self.assertEqual(plain_length("120"), 120.0)
        self.assertEqual(plain_length(" 12.5px "), 12.5)
        self.assertEqual(plain_length(".5"), 0.5)
        self.assertEqual(plain_length("1e3"), 1000.0)

    def test_a_long_run_that_is_no_length_is_refused_at_once(self):
        # Read before the drawing process and its clock start.
        for value in ("1" * 200_000 + "x", "1" + " " * 200_000 + "x"):
            started = time.monotonic()
            self.assertIsNone(plain_length(value))
            self.assertLess(time.monotonic() - started, 1)

    def test_an_absolute_length_is_in_css_pixels(self):
        for value in ("1in", "2.54cm", "25.4mm", "72pt", "6pc", " 1 IN "):
            self.assertAlmostEqual(plain_length(value), 96.0, msg=value)

    def test_a_relative_length_is_none(self):
        for value in ("100%", "3em", "", None, "auto"):
            self.assertIsNone(plain_length(value), value)

    def test_a_length_no_number_can_hold_is_none(self):
        self.assertIsNone(plain_length("1e309"))

    def test_a_view_box_no_number_can_hold_is_none(self):
        for box in ("0 0 1e309 10", "0 0 nan 10", "-inf 0 10 10"):
            root = parse_svg(f'<svg {NS} viewBox="{box}"/>'.encode())
            self.assertIsNone(view_box(root), box)

    def test_a_fitted_size_holds_at_any_scale(self):
        self.assertEqual(fit_size(1e-320, 2e-320, 1024), (512, 1024))
        self.assertEqual(fit_size(1e308, 1e-308, 100), (100, 1))
        self.assertEqual(fit_size(300, 100, 90), (90, 30))

    def test_view_box_takes_spaces_and_commas(self):
        root = parse_svg(f'<svg {NS} viewBox="-5,0 40 20"/>'.encode())

        self.assertEqual(view_box(root), (-5.0, 0.0, 40.0, 20.0))

    def test_a_view_box_that_draws_nothing_is_none(self):
        for box in ("0 0 0 10", "0 0 10", "a b c d", ""):
            root = parse_svg(f'<svg {NS} viewBox="{box}"/>'.encode())
            self.assertIsNone(view_box(root), box)


class RasterizeSvgTests(SimpleTestCase):
    def test_the_longest_side_is_the_size_asked_for(self):
        svg = f'<svg {NS} viewBox="0 0 200 100"><rect width="200" height="100"/></svg>'

        image = _image(rasterize_svg(svg.encode(), max_side=300))

        self.assertEqual(image.size, (300, 150))

    def test_a_size_in_inches_keeps_its_proportions(self):
        svg = f'<svg {NS} width="2in" height="1in"><rect width="5" height="5"/></svg>'

        image = _image(rasterize_svg(svg.encode(), max_side=200))

        self.assertEqual(image.size, (200, 100))

    def test_the_size_the_document_declares_is_never_drawn(self):
        svg = (
            f'<svg {NS} width="100000" height="50000" viewBox="0 0 2 1">'
            '<rect width="2" height="1"/></svg>'
        )

        image = _image(rasterize_svg(svg.encode(), max_side=64))

        self.assertEqual(image.size, (64, 32))

    def test_transparency_comes_out_white(self):
        svg = f'<svg {NS} viewBox="0 0 10 10"><rect width="5" height="10"/></svg>'

        image = _image(rasterize_svg(svg.encode(), max_side=10))

        self.assertEqual(image.getpixel((8, 5)), (255, 255, 255))
        self.assertEqual(image.getpixel((2, 5)), (0, 0, 0))

    def test_a_file_on_the_server_is_not_read(self):
        with tempfile.TemporaryDirectory() as folder:
            red = Path(folder) / "red.png"
            Image.new("RGB", (10, 10), (255, 0, 0)).save(red)
            svg = (
                f'<svg {NS} xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'viewBox="0 0 10 10"><image xlink:href="{red.as_uri()}" '
                'width="10" height="10"/></svg>'
            )

            image = _image(rasterize_svg(svg.encode(), max_side=10))

        self.assertNotEqual(image.getpixel((5, 5)), (255, 0, 0))

    def test_a_size_no_number_can_hold_is_refused_like_any_other_fault(self):
        # Its callers fall back on an SvgError: an arithmetic error got past them.
        svg = f'<svg {NS} width="1e309" height="10"><rect width="5" height="5"/></svg>'

        with self.assertRaises(SvgError):
            rasterize_svg(svg.encode(), max_side=16)

    def test_a_document_that_cannot_be_drawn_says_so(self):
        with self.assertRaises(SvgError):
            rasterize_svg(b"not an svg")


def _uses(target, count, level):
    copies = "".join(f'<use href="#{target}"/>' for _ in range(count))
    return f'<g id="{level}">{copies}</g>'


class DrawingCostTests(SimpleTestCase):
    def test_copies_of_copies_are_stopped_by_the_clock(self):
        # Ten levels of ten copies: under 2 KB, ten billion shapes to draw.
        levels = ['<g id="l0"><rect width="1" height="1"/></g>']
        levels += [_uses(f"l{i - 1}", 10, f"l{i}") for i in range(1, 11)]
        svg = f'<svg {NS} viewBox="0 0 10 10"><defs>{"".join(levels)}</defs>'
        svg += '<use href="#l10"/></svg>'

        started = time.monotonic()
        with self.assertRaisesRegex(SvgError, "more than 2 seconds"):
            rasterize_svg(svg.encode(), max_side=10, timeout=2)

        self.assertLess(time.monotonic() - started, 10)

    @skipUnless(_HAS_RLIMITS, "memory caps need POSIX rlimits")
    def test_a_nested_gzip_bomb_is_stopped_by_the_memory_cap(self):
        # 300 MB of spaces, gzipped inside a data URL: cairosvg inflates it whole.
        packer = zlib.compressobj(9, zlib.DEFLATED, 31)
        inner = [packer.compress(f"<svg {NS} width='1' height='1'>".encode())]
        inner += [packer.compress(b" " * (1 << 20)) for _ in range(300)]
        inner += [packer.compress(b"</svg>"), packer.flush()]
        url = "data:image/svg+xml;base64," + base64.b64encode(b"".join(inner)).decode()
        svg = (
            f'<svg {NS} viewBox="0 0 10 10">'
            f'<image width="10" height="10" href="{url}"/></svg>'
        )

        with self.assertRaisesRegex(SvgError, "MemoryError"):
            rasterize_svg(svg.encode(), max_side=10)

    def test_a_shape_reused_many_times_is_drawn(self):
        dots = "".join(
            f'<use xlink:href="#dot" x="{i % 10}" y="{i // 10}"/>' for i in range(100)
        )
        svg = (
            f'<svg {NS} xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 10 10">'
            f'<defs><rect id="dot" width="0.5" height="0.5"/></defs>{dots}</svg>'
        )

        image = _image(rasterize_svg(svg.encode(), max_side=20))

        self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))

    def test_a_document_cairosvg_refuses_says_why(self):
        svg = f'<svg {NS} viewBox="0 0 10 10"><g id="a"><use href="#a"/></g></svg>'

        with self.assertRaisesRegex(SvgError, "could not be drawn"):
            rasterize_svg(svg.encode(), max_side=10)
