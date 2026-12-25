"""What a model is handed of a photo: the picture as displayed, scaled down."""

import io

import numpy as np
from django.core.files.base import ContentFile
from django.test import SimpleTestCase
from PIL import ExifTags, Image, ImageOps

from workspace.files.tests.rasters import (
    dng_bytes,
    heic_bytes,
    jxl_from_jpeg,
    recorded_copies,
)
from workspace.photos.services.photo_decoding import decode_photo

SIZE = 64


class _File:
    """What decode_photo reads of a File row."""

    def __init__(self, data):
        self.content = ContentFile(data, name="photo")


def _picture(mode="RGB", size=(160, 120)):
    """A picture no two corners of which look alike, so a turn shows."""
    width, height = size
    x, y = np.meshgrid(np.linspace(0, 255, width), np.linspace(0, 255, height))
    pixels = np.stack([x, y, 255 - x], axis=-1).astype(np.uint8)
    return Image.fromarray(pixels).convert(mode)


def _encoded(image, image_format, *, orientation=None):
    exif = Image.Exif()
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    buffer = io.BytesIO()
    image.save(buffer, format=image_format, exif=exif)
    return buffer.getvalue()


def _as_displayed(data, size):
    """The picture of *data*, by the longest way: a copy at every step."""
    with Image.open(io.BytesIO(data)) as image:
        image.draft("RGB", (size, size))
        shown = ImageOps.exif_transpose(image).convert("RGB")
    shown.thumbnail((size, size), Image.LANCZOS)
    return shown


class DecodePhotoTests(SimpleTestCase):
    def _assert_as_displayed(self, data):
        decoded = decode_photo(_File(data), SIZE, reader="Test")

        self.assertEqual(decoded.mode, "RGB")
        np.testing.assert_array_equal(
            np.asarray(decoded), np.asarray(_as_displayed(data, SIZE))
        )
        return decoded

    def test_the_orientation_turns_the_pixels(self):
        for image_format in ("JPEG", "PNG", "WEBP", "TIFF"):
            for orientation in (None, 1, 3, 6, 7):
                with self.subTest(format=image_format, orientation=orientation):
                    decoded = self._assert_as_displayed(
                        _encoded(_picture(), image_format, orientation=orientation)
                    )
                    turned = orientation in (6, 7)
                    self.assertEqual(decoded.size, (48, SIZE) if turned else (SIZE, 48))

    def test_every_mode_comes_out_as_rgb(self):
        for mode, image_format in (
            ("L", "JPEG"),
            ("CMYK", "JPEG"),
            ("RGBA", "PNG"),
            ("P", "PNG"),
            ("P", "GIF"),
        ):
            with self.subTest(mode=mode, format=image_format):
                self._assert_as_displayed(_encoded(_picture(mode), image_format))

    def test_the_formats_read_through_a_plugin(self):
        for name, data in (
            ("heic", heic_bytes(size=(160, 120))),
            ("heic of two pictures", heic_bytes(size=(160, 120), pictures=2)),
            ("jxl", jxl_from_jpeg(_encoded(_picture(), "JPEG", orientation=6))),
            ("dng", dng_bytes(orientation=6)),
        ):
            with self.subTest(format=name):
                decoded = self._assert_as_displayed(data)
                self.assertEqual(max(decoded.size), SIZE)

    def test_a_photo_is_never_copied_at_its_full_size(self):
        # Neither format has a smaller size to decode at.
        for name, data in (
            ("heic", heic_bytes(size=(160, 120))),
            ("png", _encoded(_picture(), "PNG", orientation=6)),
        ):
            with self.subTest(format=name):
                with recorded_copies() as sizes:
                    decode_photo(_File(data), SIZE, reader="Test")

                self.assertNotIn((160, 120), sizes)
                self.assertNotIn((120, 160), sizes)

    def test_the_picture_does_not_hold_its_file(self):
        decoded = decode_photo(_File(_encoded(_picture(), "PNG")), SIZE, reader="Test")

        self.assertIs(type(decoded), Image.Image)

    def test_bytes_that_are_no_picture(self):
        self.assertIsNone(decode_photo(_File(b"no picture"), SIZE, reader="Test"))
