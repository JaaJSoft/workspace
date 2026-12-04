"""JPEG XL images: detection, and decoding through libjxl."""

import io
from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from PIL import ExifTags, Image, ImageOps, UnidentifiedImageError

from workspace.files.services import jpeg_xl, tree
from workspace.files.services.detection import (
    detect_from_bytes,
    detect_from_name,
    detect_from_stream,
)
from workspace.files.services.image_edits import render_edited
from workspace.files.services.thumbnails.generation import generate_thumbnail
from workspace.files.tests.rasters import (
    box,
    exif_box,
    jxl_bytes,
    jxl_container,
    jxl_from_jpeg,
)
from workspace.photos.services.exif import read_metadata

User = get_user_model()


def _exif(*, orientation=None):
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "Fujifilm"
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = (
        "2024:07:14 18:32:05"
    )
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = (48.0, 51.0, 30.0)
    gps[ExifTags.GPS.GPSLongitudeRef] = "E"
    gps[ExifTags.GPS.GPSLongitude] = (2.0, 21.0, 0.0)
    return exif


def _jpeg(*, size=(64, 48), exif=None):
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 60, 40)).save(
        buffer, format="JPEG", exif=exif if exif is not None else Image.Exif()
    )
    return buffer.getvalue()


def _image(fmt):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(buffer, format=fmt)
    return buffer.getvalue()


def _close_to(pixel, expected, tolerance=6):
    return all(abs(a - b) <= tolerance for a, b in zip(pixel, expected, strict=True))


class JpegXlDetectionTests(TestCase):
    def test_a_bare_codestream_is_a_jpeg_xl(self):
        result = detect_from_stream(io.BytesIO(jxl_bytes()), "photo.jxl")

        self.assertEqual(
            (result.label, result.mime_type, result.group),
            ("jxl", "image/jxl", "image"),
        )

    def test_a_container_is_a_jpeg_xl_rather_than_an_archive(self):
        self.assertEqual(detect_from_bytes(jxl_bytes(container=True)).label, "jxl")

    def test_the_content_decides_whatever_the_name(self):
        result = detect_from_stream(io.BytesIO(jxl_from_jpeg(_jpeg())), "IMG_0001.jpg")

        self.assertEqual(result.label, "jxl")

    def test_another_image_named_jxl_keeps_its_type(self):
        for fmt, label in (("JPEG", "jpeg"), ("PNG", "png")):
            with self.subTest(fmt):
                result = detect_from_stream(io.BytesIO(_image(fmt)), "photo.jxl")
                self.assertEqual(result.label, label)

    def test_the_stream_is_left_where_it_was(self):
        stream = io.BytesIO(jxl_bytes(container=True))

        detect_from_stream(stream, "photo.jxl")

        self.assertEqual(stream.tell(), 0)

    def test_the_extension_is_known_by_name(self):
        result = detect_from_name("IMG_0001.JXL")

        self.assertEqual((result.label, result.group), ("jxl", "image"))


class JpegXlDecodingTests(TestCase):
    def test_opens_a_bare_codestream(self):
        with Image.open(io.BytesIO(jxl_bytes(size=(96, 64)))) as img:
            self.assertEqual((img.format, img.mode, img.size), ("JXL", "RGB", (96, 64)))
            self.assertTrue(_close_to(img.getpixel((48, 32)), (200, 60, 40)))

    def test_opens_a_container(self):
        with Image.open(io.BytesIO(jxl_bytes(size=(96, 64), container=True))) as img:
            self.assertEqual((img.format, img.size), ("JXL", (96, 64)))
            self.assertTrue(_close_to(img.getpixel((48, 32)), (200, 60, 40)))

    def test_a_transcoded_jpeg_keeps_its_exif(self):
        # libjxl moves the JPEG's EXIF into a Brotli-compressed box.
        metadata = read_metadata(io.BytesIO(jxl_from_jpeg(_jpeg(exif=_exif()))))

        self.assertEqual(metadata.camera_make, "Fujifilm")
        self.assertEqual(
            metadata.taken_at, datetime(2024, 7, 14, 18, 32, 5, tzinfo=UTC)
        )
        self.assertAlmostEqual(metadata.latitude, 48.858333, places=5)
        self.assertAlmostEqual(metadata.longitude, 2.35, places=5)

    def test_reads_an_uncompressed_exif_box(self):
        data = jxl_container(jxl_bytes(), exif_box(_exif()))

        with Image.open(io.BytesIO(data)) as img:
            exif = img.getexif()
            img.load()

        self.assertEqual(exif[ExifTags.Base.Make], "Fujifilm")
        self.assertEqual(
            exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal],
            "2024:07:14 18:32:05",
        )

    def test_metadata_is_read_without_decoding_the_pixels(self):
        data = jxl_from_jpeg(_jpeg(exif=_exif()))

        with patch("imagecodecs.jpegxl_decode") as decode:
            metadata = read_metadata(io.BytesIO(data))

        decode.assert_not_called()
        self.assertEqual((metadata.width, metadata.height), (64, 48))

    def test_the_orientation_turns_the_pixels_once(self):
        # libjxl writes the JPEG's orientation into the codestream and turns
        # the pixels upright while decoding; the EXIF one must not turn them
        # again.
        data = jxl_from_jpeg(_jpeg(size=(64, 48), exif=_exif(orientation=6)))

        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual(img.size, (48, 64))
            self.assertNotIn(ExifTags.Base.Orientation, img.getexif())
            self.assertEqual(ImageOps.exif_transpose(img).size, (48, 64))
        metadata = read_metadata(io.BytesIO(data))
        self.assertEqual((metadata.width, metadata.height), (48, 64))

    def test_an_animation_opens_on_its_first_frame(self):
        with Image.open(io.BytesIO(jxl_bytes(size=(30, 20), frames=3))) as img:
            self.assertEqual(img.size, (30, 20))
            self.assertTrue(_close_to(img.getpixel((15, 10)), (200, 60, 40)))

    def test_deep_and_grey_images_come_out_in_eight_bits(self):
        import imagecodecs
        import numpy

        rgba16 = numpy.full((20, 30, 4), (51400, 15420, 10280, 65535), numpy.uint16)
        grey = numpy.full((20, 30), 128, numpy.uint8)
        for pixels, mode, expected in (
            (rgba16, "RGBA", (200, 60, 40, 255)),
            (grey, "L", 128),
        ):
            with self.subTest(mode):
                data = imagecodecs.jpegxl_encode(pixels, lossless=True)
                with Image.open(io.BytesIO(data)) as img:
                    self.assertEqual((img.mode, img.size), (mode, (30, 20)))
                    self.assertEqual(img.getpixel((5, 5)), expected)

    def test_other_images_still_open_with_their_own_plugin(self):
        for fmt in ("JPEG", "PNG", "WEBP"):
            with self.subTest(fmt), Image.open(io.BytesIO(_image(fmt))) as img:
                self.assertEqual((img.format, img.size), (fmt, (40, 30)))

    def test_a_file_cut_short_fails_on_load(self):
        data = jxl_bytes(size=(256, 256), container=True)

        with Image.open(io.BytesIO(data[: len(data) // 2])) as img:
            self.assertEqual(img.size, (256, 256))
            with self.assertRaises(OSError):
                img.load()

    def test_garbage_behind_the_signature_is_unidentified(self):
        with self.assertRaises(UnidentifiedImageError):
            Image.open(io.BytesIO(b"\xff\x0a" + b"\x00" * 100))


class ExifBoxTests(TestCase):
    """The container walk that finds the Exif box, past what libjxl writes."""

    def test_a_box_with_a_64_bit_size_is_stepped_over(self):
        data = (
            box(b"JXL ", b"\r\n\x87\n")
            + box(b"ftyp", b"jxl \x00\x00\x00\x00jxl ")
            + box(b"jxlc", jxl_bytes(), large=True)
            + exif_box(_exif())
        )

        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual(img.getexif()[ExifTags.Base.Make], "Fujifilm")

    def test_a_compressed_box_of_another_type_is_skipped(self):
        import imagecodecs

        xmp = box(b"brob", b"xml " + imagecodecs.brotli_encode(b"<x:xmpmeta/>"))
        data = jxl_container(jxl_bytes(), xmp, exif_box(_exif()))

        self.assertTrue(jpeg_xl.exif_block(data).startswith(b"Exif\x00\x00"))

    def test_an_exif_block_past_the_cap_is_left_out(self):
        data = jxl_from_jpeg(_jpeg(exif=_exif()))

        with patch.object(jpeg_xl, "MAX_EXIF_SIZE", 16):
            with Image.open(io.BytesIO(data)) as img:
                self.assertEqual(dict(img.getexif()), {})
                self.assertEqual(img.size, (64, 48))

    def test_a_box_shorter_than_its_header_ends_the_walk(self):
        broken = b"\x00\x00\x00\x04Exif" + exif_box(_exif())

        self.assertIsNone(jpeg_xl.exif_block(jxl_container(jxl_bytes(), broken)))

    def test_a_bare_codestream_has_none(self):
        self.assertIsNone(jpeg_xl.exif_block(jxl_bytes()))


class JpegXlSizeCapTests(TestCase):
    """libjxl decodes from memory: a file past the cap is never read whole."""

    def test_it_does_not_open(self):
        data = jxl_bytes()

        with patch.object(jpeg_xl, "MAX_JXL_SIZE", len(data) - 1):
            with self.assertRaises(UnidentifiedImageError):
                Image.open(io.BytesIO(data))


class JpegXlFileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="jxl", password="x")

    def _upload(self, data, name="IMG_0001.jxl"):
        return tree.create_file(
            owner=self.user, name=name, content=ContentFile(data, name=name)
        )

    def test_an_upload_is_typed_as_an_image(self):
        file_obj = self._upload(jxl_bytes(container=True))

        self.assertEqual(
            (file_obj.type, file_obj.category, file_obj.mime_type),
            ("jxl", "image", "image/jxl"),
        )

    def test_the_content_is_served_as_image_jxl(self):
        file_obj = self._upload(jxl_bytes())
        self.client.force_login(self.user)

        response = self.client.get(f"/api/v1/files/{file_obj.uuid}/content")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jxl")

    def test_an_upload_gets_a_thumbnail(self):
        file_obj = self._upload(jxl_bytes(size=(1000, 500)))

        self.assertTrue(generate_thumbnail(file_obj))

    def test_an_edited_jpeg_xl_downloads_as_a_jpeg_with_its_exif(self):
        file_obj = self._upload(jxl_from_jpeg(_jpeg(exif=_exif())))
        file_obj.image_edit = {"rotation": 90}

        content, content_type, filename = render_edited(file_obj)

        self.assertEqual((content_type, filename), ("image/jpeg", "IMG_0001.jpg"))
        with Image.open(io.BytesIO(content)) as img:
            self.assertEqual(img.size, (48, 64))
            self.assertEqual(img.getexif()[ExifTags.Base.Make], "Fujifilm")
