"""Output-behavior tests for the thumbnail generation service.

These pin the observable result of generate_thumbnail (format, size,
aspect-ratio, alpha handling) so the draft-mode decoding optimization can be
made with a safety net - the optimization must not change any of these.
"""

import io
import logging

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from PIL import ExifTags, Image

from workspace.files.services import tree
from workspace.files.services.thumbnails.generation import (
    THUMBNAIL_MAX_SIZE,
    generate_thumbnail,
    get_thumbnail_path,
)
from workspace.files.tests.rasters import (
    avif_bytes,
    dng_bytes,
    heic_bytes,
    recorded_copies,
)

User = get_user_model()
logger = logging.getLogger(__name__)


def _image_bytes(mode, size, fmt, color):
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class GenerateThumbnailOutputTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="thumbgen", password="p")

    def _make_file(self, name, data, ftype, mime):
        f = tree.create_file(
            owner=self.user,
            name=name,
            content=ContentFile(data, name=name),
            mime_type=mime,
        )
        f.type = ftype
        f.save(update_fields=["type"])
        self.addCleanup(self._cleanup_thumb, f.uuid)
        return f

    def _cleanup_thumb(self, uuid):
        path = get_thumbnail_path(uuid)
        try:
            if default_storage.exists(path):
                default_storage.delete(path)
        except PermissionError, OSError:
            # Thumbnail cleanup is best-effort: a blocked or unavailable
            # delete (e.g. Windows file lock) must not fail the test run.
            logger.debug("could not delete test thumbnail %s", uuid)

    def _open_thumb(self, uuid):
        path = get_thumbnail_path(uuid)
        self.assertTrue(default_storage.exists(path), "thumbnail was not written")
        with default_storage.open(path, "rb") as fh:
            data = fh.read()
        img = Image.open(io.BytesIO(data))
        img.load()
        return img

    def test_large_jpeg_capped_to_max_size_as_webp(self):
        # A source larger than the box exercises the downscale path (and the
        # JPEG draft-mode decode). 2000x1500 fits to 512x384 keeping aspect.
        data = _image_bytes("RGB", (2000, 1500), "JPEG", (10, 120, 200))
        f = self._make_file("big.jpg", data, "jpeg", "image/jpeg")

        self.assertTrue(generate_thumbnail(f))

        img = self._open_thumb(f.uuid)
        self.assertEqual(img.format, "WEBP")
        self.assertLessEqual(max(img.size), max(THUMBNAIL_MAX_SIZE))
        self.assertEqual(img.size, (512, 384))

    def test_the_source_exif_is_not_carried_over(self):
        # The original keeps its GPS position; the thumbnail, which every
        # file grid and the photo timeline serve, must not.
        exif = Image.Exif()
        gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
        gps[ExifTags.GPS.GPSLatitudeRef] = "N"
        gps[ExifTags.GPS.GPSLatitude] = (48.0, 51.0, 30.0)
        gps[ExifTags.GPS.GPSLongitudeRef] = "E"
        gps[ExifTags.GPS.GPSLongitude] = (2.0, 17.0, 40.0)
        exif[ExifTags.Base.Model] = "iPhone 15 Pro"
        buf = io.BytesIO()
        Image.new("RGB", (800, 600), (10, 120, 200)).save(buf, "JPEG", exif=exif)
        f = self._make_file("gps.jpg", buf.getvalue(), "jpeg", "image/jpeg")

        self.assertTrue(generate_thumbnail(f))

        img = self._open_thumb(f.uuid)
        self.assertNotIn("exif", img.info)
        self.assertEqual(dict(img.getexif()), {})

    def test_a_photo_stored_sideways_is_turned_upright(self):
        # A JPEG reaches the turn already scaled down, a PNG at its full size.
        halves = Image.new("RGB", (800, 600), (200, 30, 30))
        halves.paste((30, 30, 200), (400, 0, 800, 600))
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        for name, image_format in (("turned.jpg", "JPEG"), ("turned.png", "PNG")):
            with self.subTest(format=image_format):
                buf = io.BytesIO()
                halves.save(buf, image_format, exif=exif)
                f = self._make_file(name, buf.getvalue(), image_format.lower(), "")

                self.assertTrue(generate_thumbnail(f))

                img = self._open_thumb(f.uuid).convert("RGB")
                self.assertEqual(img.size, (384, 512))
                # Turned clockwise: the left half is on top.
                self.assertGreater(img.getpixel((192, 100))[0], 150)
                self.assertGreater(img.getpixel((192, 400))[2], 150)

    def test_a_photo_is_never_copied_at_its_full_size(self):
        # One that holds several pictures keeps its decoder after the first.
        for pictures in (1, 2):
            with self.subTest(pictures=pictures):
                data = heic_bytes(size=(1000, 500), pictures=pictures)
                f = self._make_file(f"{pictures}.HEIC", data, "heif", "image/heic")

                with recorded_copies() as sizes:
                    self.assertTrue(generate_thumbnail(f))

                self.assertNotIn((1000, 500), sizes)
                img = self._open_thumb(f.uuid).convert("RGB")
                self.assertEqual(img.size, (512, 256))
                self.assertGreater(img.getpixel((256, 128))[0], 150)

    def test_landscape_png_aspect_ratio_preserved(self):
        data = _image_bytes("RGB", (1000, 500), "PNG", (0, 80, 0))
        f = self._make_file("wide.png", data, "png", "image/png")

        self.assertTrue(generate_thumbnail(f))

        img = self._open_thumb(f.uuid)
        self.assertEqual(img.size, (512, 256))

    def test_rgba_png_flattened_to_rgb(self):
        data = _image_bytes("RGBA", (400, 400), "PNG", (255, 0, 0, 128))
        f = self._make_file("alpha.png", data, "png", "image/png")

        self.assertTrue(generate_thumbnail(f))

        img = self._open_thumb(f.uuid)
        # Alpha is composited onto a white background, so the WebP is RGB.
        self.assertEqual(img.mode, "RGB")

    def test_heic_upload_gets_a_thumbnail(self):
        # Not forced through _make_file: the upload's own detection has to
        # read the photo as an image for the thumbnail to be generated.
        name = "IMG_0001.HEIC"
        f = tree.create_file(
            owner=self.user,
            name=name,
            content=ContentFile(heic_bytes(size=(1000, 500)), name=name),
        )
        self.addCleanup(self._cleanup_thumb, f.uuid)

        self.assertTrue(generate_thumbnail(f))

        self.assertEqual(self._open_thumb(f.uuid).size, (512, 256))

    def test_raw_upload_gets_a_thumbnail_of_its_preview(self):
        name = "IMG_0001.DNG"
        f = tree.create_file(
            owner=self.user,
            name=name,
            content=ContentFile(dng_bytes(preview_size=(1000, 500)), name=name),
        )
        self.addCleanup(self._cleanup_thumb, f.uuid)

        self.assertTrue(generate_thumbnail(f))

        self.assertEqual(self._open_thumb(f.uuid).size, (512, 256))

    def test_avif_gets_a_thumbnail(self):
        f = self._make_file("photo.avif", avif_bytes(size=(1000, 500)), "avif", "")

        self.assertTrue(generate_thumbnail(f))

        self.assertEqual(self._open_thumb(f.uuid).size, (512, 256))

    def test_svg_rasterized_to_square_webp(self):
        # cairosvg letterboxes a non-square SVG into the requested square box;
        # the thumbnail is a 512x512 WebP with the artwork centered. This pins
        # that behavior (so a future "tighten SVG dims" change is a conscious one).
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100">'
            b'<rect width="400" height="100" fill="red"/></svg>'
        )
        f = self._make_file("logo.svg", svg, "svg", "image/svg+xml")

        self.assertTrue(generate_thumbnail(f))

        img = self._open_thumb(f.uuid)
        self.assertEqual(img.format, "WEBP")
        self.assertEqual(img.size, THUMBNAIL_MAX_SIZE)
