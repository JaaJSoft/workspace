import io

from django.test import SimpleTestCase
from PIL import Image

from workspace.ai.services.vision import image_part, seen_image
from workspace.files.tests.rasters import avif_bytes, dng_bytes, heic_bytes, jxl_bytes


def _picture(image_format, mode="RGB", size=(64, 48), **options):
    buffer = io.BytesIO()
    Image.new(mode, size).save(buffer, format=image_format, **options)
    return buffer.getvalue()


class SeenImageTests(SimpleTestCase):
    """What a vision backend is sent, whatever the format of the image."""

    def test_the_formats_backends_decode_go_out_as_they_are(self):
        for mime_type in (
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/gif",
            "IMAGE/PNG; charset=binary",
        ):
            with self.subTest(mime_type=mime_type):
                self.assertEqual(seen_image(b"bytes", mime_type), (b"bytes", mime_type))

    def test_any_other_raster_goes_out_as_a_jpeg(self):
        for mime_type, data in (
            ("image/heif", heic_bytes()),
            ("image/avif", avif_bytes()),
            ("image/jxl", jxl_bytes()),
            ("image/tiff", _picture("TIFF")),
            ("image/tiff", _picture("TIFF", mode="CMYK")),
            ("image/bmp", _picture("BMP")),
            ("image/x-adobe-dng", dng_bytes()),
        ):
            with self.subTest(mime_type=mime_type):
                seen, seen_type = seen_image(data, mime_type)
                self.assertEqual(seen_type, "image/jpeg")
                self.assertEqual(Image.open(io.BytesIO(seen)).format, "JPEG")

    def test_transparency_is_kept_in_a_png(self):
        seen, seen_type = seen_image(_picture("TIFF", mode="RGBA"), "image/tiff")

        self.assertEqual(seen_type, "image/png")
        self.assertEqual(Image.open(io.BytesIO(seen)).mode, "RGBA")

    def test_a_large_photo_is_scaled_down(self):
        seen, _ = seen_image(_picture("TIFF", size=(4000, 2000)), "image/tiff")

        self.assertEqual(Image.open(io.BytesIO(seen)).size, (2048, 1024))

    def test_a_photo_is_sent_upright_and_without_its_metadata(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x010F] = "Maker"
        seen, _ = seen_image(_picture("TIFF", exif=exif), "image/tiff")

        shown = Image.open(io.BytesIO(seen))
        self.assertEqual(shown.size, (48, 64))
        self.assertEqual(dict(shown.getexif()), {})

    def test_what_cannot_be_decoded_is_not_shown(self):
        avif = avif_bytes(size=(640, 480))
        for mime_type, data in (
            ("image/heif", b"not a photo"),
            ("image/heif", heic_bytes()[:-50]),
            ("image/avif", avif[:-50]),
            ("image/avif", avif[:-50] + bytes(50)),
            ("", b"no type"),
        ):
            with self.subTest(mime_type=mime_type, size=len(data)):
                self.assertIsNone(image_part(data, mime_type))
