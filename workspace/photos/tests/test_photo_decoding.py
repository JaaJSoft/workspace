"""What a model is handed of a photo: the picture as displayed, scaled down."""

import contextlib
import gc
import hashlib
import io
import weakref
from unittest.mock import patch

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
from workspace.photos.services.photo_decoding import decode_photo, decoded_once

SIZE = 64


class _File:
    """What decode_photo reads of a File row."""

    def __init__(self, data):
        self.content = ContentFile(data, name="photo")
        self.content_hash = hashlib.sha256(data).hexdigest()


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
    def _assert_as_displayed(self, data, size=SIZE):
        decoded = decode_photo(_File(data), size, reader="Test")

        self.assertEqual(decoded.mode, "RGB")
        np.testing.assert_array_equal(
            np.asarray(decoded), np.asarray(_as_displayed(data, size))
        )
        return decoded

    def test_a_photo_scales_to_any_size_the_way_a_thumbnail_does(self):
        for picture_size in ((1201, 899), (899, 1201), (1000, 7), (40, 30)):
            data = _encoded(_picture(size=picture_size), "PNG")
            for size in (16, 45, SIZE, 1201):
                with self.subTest(picture=picture_size, size=size):
                    self._assert_as_displayed(data, size)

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


@contextlib.contextmanager
def _decodings():
    """Every photo decoded while the block runs, as weak references: turning
    it is what reads its pixels."""
    photos = []
    turn = ImageOps.exif_transpose

    def recorded(image, **kwargs):
        photos.append(weakref.ref(image))
        return turn(image, **kwargs)

    with patch.object(ImageOps, "exif_transpose", recorded):
        yield photos


class DecodedOnceTests(SimpleTestCase):
    SIZES = (SIZE, 32, 200)

    def _whole_photos(self):
        """Photos with no smaller size to decode at."""
        return (
            ("heic", heic_bytes(size=(160, 120))),
            ("png", _encoded(_picture("RGBA"), "PNG", orientation=6)),
            ("webp", _encoded(_picture(size=(131, 97)), "WEBP")),
            ("jxl", jxl_from_jpeg(_encoded(_picture(), "JPEG", orientation=6))),
        )

    def test_one_decoding_serves_every_size(self):
        for name, data in self._whole_photos():
            with self.subTest(format=name):
                photo = _File(data)
                alone = [
                    decode_photo(photo, size, reader="Test") for size in self.SIZES
                ]

                with _decodings() as decodings, decoded_once(self.SIZES):
                    shared = [
                        decode_photo(photo, size, reader="Test") for size in self.SIZES
                    ]

                self.assertEqual(len(decodings), 1)
                for one, other in zip(alone, shared, strict=True):
                    np.testing.assert_array_equal(np.asarray(one), np.asarray(other))

    def test_the_full_size_photo_is_gone_before_its_first_reader_works(self):
        for name, data in self._whole_photos():
            with self.subTest(format=name):
                with _decodings() as decodings, decoded_once(self.SIZES):
                    decode_photo(_File(data), SIZE, reader="Test")
                    gc.collect()

                    self.assertIsNone(decodings[0]())

    def test_new_bytes_are_decoded_again(self):
        red, blue = (
            _File(_encoded(Image.new("RGB", (160, 120), colour), "PNG"))
            for colour in ("red", "blue")
        )

        with decoded_once(self.SIZES):
            decode_photo(red, SIZE, reader="Test")
            after = [decode_photo(blue, size, reader="Test") for size in self.SIZES]

        self.assertEqual([image.getpixel((0, 0)) for image in after], [(0, 0, 255)] * 3)

    def test_a_size_that_was_not_announced_is_decoded_for_itself(self):
        photo = _File(_encoded(_picture(), "PNG"))

        with _decodings() as decodings, decoded_once([32]):
            decode_photo(photo, 32, reader="Test")
            decoded = decode_photo(photo, SIZE, reader="Test")

        self.assertEqual(len(decodings), 2)
        self.assertEqual(max(decoded.size), SIZE)

    def test_a_jpeg_is_still_decoded_at_the_size_of_each_reader(self):
        photo = _File(_encoded(_picture(size=(640, 480)), "JPEG"))
        alone = [decode_photo(photo, size, reader="Test") for size in self.SIZES]

        with decoded_once(self.SIZES):
            within = [decode_photo(photo, size, reader="Test") for size in self.SIZES]

        for one, other in zip(alone, within, strict=True):
            np.testing.assert_array_equal(np.asarray(one), np.asarray(other))

    def test_nothing_is_kept_past_the_block(self):
        photo = _File(_encoded(_picture(), "PNG"))
        with decoded_once(self.SIZES):
            decode_photo(photo, SIZE, reader="Test")

        with _decodings() as decodings:
            decode_photo(photo, SIZE, reader="Test")

        self.assertEqual(len(decodings), 1)

    def test_a_photo_that_cannot_be_read_is_refused_to_each_reader(self):
        photo = _File(b"no picture")

        with decoded_once(self.SIZES):
            self.assertEqual(
                [decode_photo(photo, size, reader="Test") for size in self.SIZES],
                [None] * 3,
            )
