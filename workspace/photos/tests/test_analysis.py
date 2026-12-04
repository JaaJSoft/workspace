from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import ExifTags, Image
from PIL.TiffImagePlugin import IFDRational

from workspace.files.models import File, FileScan
from workspace.files.services import trash, tree
from workspace.files.services.content_writes import update_content
from workspace.files.tests.rasters import (
    dng_bytes,
    exif_box,
    heic_bytes,
    jxl_bytes,
    jxl_container,
    jxl_from_jpeg,
)
from workspace.files.tests.videos import clip_bytes, requires_ffmpeg
from workspace.photos.models import MediaItem
from workspace.photos.services.analysis import (
    ANALYSIS_VERSIONS,
    analyze_media,
    is_media_candidate,
    library_extensions,
    pending_media_qs,
)
from workspace.photos.services.exif import PhotoMetadata
from workspace.users.services.settings import set_setting

from .images import jpeg_bytes, make_video, png_bytes, upload

User = get_user_model()


def _shot_jpeg():
    """A phone photo: lens, exposure settings and a GPS fix."""
    return jpeg_bytes(
        taken="2024:07:14 18:32:05",
        make="Apple",
        model="iPhone 15 Pro",
        exif_tags={
            ExifTags.Base.LensMake: "Apple",
            ExifTags.Base.LensModel: "iPhone 15 Pro back camera 6.765mm f/1.78",
            ExifTags.Base.FNumber: IFDRational(178, 100),
            ExifTags.Base.ExposureTime: IFDRational(1, 120),
            ExifTags.Base.ISOSpeedRatings: 100,
            ExifTags.Base.FocalLength: IFDRational(6765, 1000),
            ExifTags.Base.FocalLengthIn35mmFilm: 26,
            ExifTags.Base.ExposureBiasValue: IFDRational(0, 1),
            ExifTags.Base.Flash: 0x10,
        },
        gps={
            ExifTags.GPS.GPSLatitudeRef: "N",
            ExifTags.GPS.GPSLatitude: (48.0, 51.0, 30.24),
            ExifTags.GPS.GPSLongitudeRef: "E",
            ExifTags.GPS.GPSLongitude: (2.0, 17.0, 40.2),
            ExifTags.GPS.GPSAltitude: IFDRational(35, 1),
        },
    )


class AnalyzePhotoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def tearDown(self):
        cache.clear()

    def test_writes_capture_date_dimensions_and_camera(self):
        f = upload(
            self.user,
            "beach.jpg",
            jpeg_bytes(
                size=(64, 48),
                taken="2024:07:14 18:32:05",
                offset="+02:00",
                orientation=6,
                make="Canon",
                model="EOS R6",
            ),
        )

        photo = analyze_media(f)

        self.assertEqual(photo.file_id, f.pk)
        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 16, 32, 5, tzinfo=UTC))
        self.assertEqual((photo.width, photo.height), (48, 64))
        self.assertEqual((photo.camera_make, photo.camera_model), ("Canon", "EOS R6"))
        self.assertEqual(photo.content_hash, f.content_hash)
        self.assertIsNotNone(photo.analyzed_at)

    def test_reads_a_heic_off_a_phone(self):
        exif = Image.Exif()
        exif[ExifTags.Base.Make] = "Apple"
        exif[ExifTags.Base.Orientation] = 6
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = (
            "2024:07:14 18:32:05"
        )
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.OffsetTimeOriginal] = "+02:00"
        f = upload(self.user, "IMG_0001.HEIC", heic_bytes(size=(64, 48), exif=exif))

        photo = analyze_media(f)

        self.assertEqual(photo.media_type, MediaItem.MediaType.PHOTO)
        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 16, 32, 5, tzinfo=UTC))
        self.assertEqual((photo.width, photo.height), (48, 64))
        self.assertEqual(photo.camera_make, "Apple")

    def test_reads_a_jpeg_xl_recompressed_from_a_phone_jpeg(self):
        f = upload(self.user, "IMG_0001.jxl", jxl_from_jpeg(_shot_jpeg()))

        photo = analyze_media(f)

        self.assertEqual(f.type, "jxl")
        self.assertEqual(photo.media_type, MediaItem.MediaType.PHOTO)
        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 18, 32, 5, tzinfo=UTC))
        self.assertEqual(photo.camera_model, "iPhone 15 Pro")
        self.assertAlmostEqual(photo.latitude, 48.8584, places=4)
        self.assertAlmostEqual(photo.longitude, 2.2945, places=4)

    def test_reads_a_jpeg_xl_exported_from_an_editor(self):
        exif = Image.Exif()
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = (
            "2023:01:02 03:04:05"
        )
        data = jxl_container(jxl_bytes(size=(64, 48)), exif_box(exif))
        f = upload(self.user, "export.jxl", data)

        photo = analyze_media(f)

        self.assertEqual(photo.taken_at, datetime(2023, 1, 2, 3, 4, 5, tzinfo=UTC))
        self.assertEqual((photo.width, photo.height), (64, 48))

    def test_reads_a_camera_raw(self):
        f = upload(self.user, "IMG_0001.DNG", dng_bytes(orientation=8))

        photo = analyze_media(f)

        self.assertEqual(f.type, "dng")
        self.assertEqual(photo.media_type, MediaItem.MediaType.PHOTO)
        self.assertEqual(photo.taken_at, datetime(2021, 5, 12, 12, 21, 21, tzinfo=UTC))
        self.assertEqual((photo.width, photo.height), (64, 96))
        self.assertEqual(photo.camera_model, "EOS R6")

    def test_writes_lens_exposure_settings_and_position(self):
        f = upload(self.user, "shot.jpg", _shot_jpeg())

        photo = analyze_media(f)

        self.assertEqual(photo.lens_make, "Apple")
        self.assertEqual(photo.lens_model, "iPhone 15 Pro back camera 6.765mm f/1.78")
        self.assertAlmostEqual(photo.f_number, 1.78)
        self.assertAlmostEqual(photo.exposure_time, 1 / 120)
        self.assertEqual(photo.iso, 100)
        self.assertAlmostEqual(photo.focal_length, 6.765)
        self.assertEqual(photo.focal_length_35mm, 26)
        self.assertEqual(photo.exposure_bias, 0)
        self.assertIs(photo.flash_fired, False)
        self.assertAlmostEqual(photo.latitude, 48.8584)
        self.assertAlmostEqual(photo.longitude, 2.2945)
        self.assertAlmostEqual(photo.altitude, 35.0)

    def test_records_the_reader_version(self):
        f = upload(self.user, "a.jpg")

        photo = analyze_media(f)

        self.assertEqual(
            photo.analysis_version, ANALYSIS_VERSIONS[MediaItem.MediaType.PHOTO]
        )

    def test_replaced_bytes_without_exif_clear_the_previous_values(self):
        f = upload(self.user, "a.jpg", _shot_jpeg())
        analyze_media(f)
        update_content(f, ContentFile(jpeg_bytes(), name="a.jpg"))
        f.refresh_from_db()

        photo = analyze_media(f)

        self.assertEqual(photo.lens_model, "")
        self.assertIsNone(photo.f_number)
        self.assertIsNone(photo.latitude)
        self.assertIsNone(photo.altitude)

    def test_no_capture_date_is_null_never_the_upload_date(self):
        f = upload(self.user, "screenshot.png", png_bytes())

        photo = analyze_media(f)

        self.assertIsNone(photo.taken_at)
        self.assertEqual((photo.width, photo.height), (32, 32))

    def test_without_a_capture_date_the_name_dates_the_photo(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        f = upload(self.user, "Screenshot_20240714-233000.png", png_bytes())

        photo = analyze_media(f)

        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 21, 30, tzinfo=UTC))
        self.assertTrue(photo.taken_at_from_name)

    def test_a_rename_during_the_analysis_dates_by_the_new_name(self):
        f = upload(self.user, "upload.tmp.png", png_bytes())

        def rename_while_reading(stream, **kwargs):
            tree.rename(File.objects.get(pk=f.pk), "2024-07-14.png")
            return PhotoMetadata()

        with patch(
            "workspace.photos.services.analysis.read_metadata",
            side_effect=rename_while_reading,
        ):
            photo = analyze_media(f)

        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 12, tzinfo=UTC))

    def test_the_capture_date_wins_over_the_name(self):
        f = upload(
            self.user,
            "IMG_20200101_120000.jpg",
            jpeg_bytes(taken="2024:07:14 18:32:05", offset="+00:00"),
        )

        photo = analyze_media(f)

        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 18, 32, 5, tzinfo=UTC))
        self.assertFalse(photo.taken_at_from_name)

    def test_an_undecodable_image_is_still_dated_by_its_name(self):
        f = upload(self.user, "IMG-20240714-WA0001.jpg", b"\xff\xd8\xff garbage")
        File.objects.filter(pk=f.pk).update(type="jpeg")
        f.refresh_from_db()

        with self.assertLogs("workspace.photos.services.analysis", "INFO"):
            photo = analyze_media(f)

        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 12, tzinfo=UTC))

    def test_wall_clock_capture_time_is_read_in_the_owners_timezone(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        f = upload(self.user, "dinner.jpg", jpeg_bytes(taken="2024:07:14 23:30:00"))

        photo = analyze_media(f)

        # 23:30 in Paris (UTC+2 in July) is 21:30 UTC, and still the 14th.
        self.assertEqual(photo.taken_at, datetime(2024, 7, 14, 21, 30, tzinfo=UTC))

    def test_second_analysis_updates_the_same_row(self):
        f = upload(self.user, "a.jpg", jpeg_bytes(taken="2024:07:14 18:32:05"))
        first = analyze_media(f)

        second = analyze_media(f)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(MediaItem.objects.filter(file=f).count(), 1)

    def test_non_image_is_left_alone(self):
        f = upload(self.user, "notes.txt", b"hello world")

        self.assertIsNone(analyze_media(f))
        self.assertFalse(MediaItem.objects.filter(file=f).exists())

    def test_svg_is_not_a_photo(self):
        f = upload(
            self.user,
            "logo.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"></svg>',
        )

        self.assertIsNone(analyze_media(f))

    def test_undecodable_image_gets_an_empty_row(self):
        f = upload(self.user, "broken.jpg", b"\xff\xd8\xff not really a jpeg")
        File.objects.filter(pk=f.pk).update(type="jpeg")
        f.refresh_from_db()

        with self.assertLogs("workspace.photos.services.analysis", "INFO"):
            photo = analyze_media(f)

        self.assertIsNotNone(photo)
        self.assertIsNone(photo.taken_at)
        self.assertIsNone(photo.width)
        self.assertIsNone(photo.height)

    def test_missing_blob_writes_nothing(self):
        f = upload(self.user, "gone.jpg")
        f.content.storage.delete(f.content.name)

        with self.assertLogs("workspace.photos.services.analysis", "WARNING"):
            self.assertIsNone(analyze_media(f))
        self.assertFalse(MediaItem.objects.filter(file=f).exists())

    def test_content_replaced_while_reading_writes_nothing(self):
        f = upload(self.user, "race.jpg", jpeg_bytes(taken="2024:07:14 18:32:05"))

        def replaced_meanwhile(stream, **kwargs):
            File.objects.filter(pk=f.pk).update(content_hash="f" * 64)
            return PhotoMetadata()

        with patch(
            "workspace.photos.services.analysis.read_metadata",
            side_effect=replaced_meanwhile,
        ):
            self.assertIsNone(analyze_media(f))
        self.assertFalse(MediaItem.objects.filter(file=f).exists())

    def test_hard_deleted_while_reading_writes_nothing(self):
        f = upload(self.user, "vanished.jpg")

        def deleted_meanwhile(stream, **kwargs):
            File.objects.filter(pk=f.pk).delete()
            return PhotoMetadata()

        with patch(
            "workspace.photos.services.analysis.read_metadata",
            side_effect=deleted_meanwhile,
        ):
            self.assertIsNone(analyze_media(f))
        self.assertFalse(MediaItem.objects.exists())


class PendingPhotosTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="bob", password="p")

    def _pending(self, **kwargs):
        return set(pending_media_qs(**kwargs).values_list("pk", flat=True))

    def test_image_without_a_row_is_pending(self):
        f = upload(self.user, "a.jpg")

        self.assertEqual(self._pending(), {f.pk})

    def test_analyzed_image_is_not(self):
        f = upload(self.user, "a.jpg")
        analyze_media(f)

        self.assertEqual(self._pending(), set())

    def test_row_describing_replaced_bytes_is_pending(self):
        f = upload(self.user, "a.jpg", jpeg_bytes(taken="2024:07:14 18:32:05"))
        analyze_media(f)

        update_content(
            f, ContentFile(jpeg_bytes(taken="2025:01:01 10:00:00"), name="a.jpg")
        )

        self.assertEqual(self._pending(), {f.pk})

    def test_file_without_a_hash_is_pending_only_without_a_row(self):
        f = upload(self.user, "legacy.jpg")
        File.objects.filter(pk=f.pk).update(content_hash="")
        f.refresh_from_db()
        self.assertEqual(self._pending(), {f.pk})

        analyze_media(f)

        self.assertEqual(self._pending(), set())

    def test_trashed_image_is_not_pending(self):
        f = upload(self.user, "a.jpg")
        trash.soft_delete(f, acting_user=self.user)

        self.assertEqual(self._pending(), set())

    def test_other_files_are_not_pending(self):
        upload(self.user, "a.txt", b"text")
        tree.create_folder(owner=self.user, name="Pictures")

        self.assertEqual(self._pending(), set())

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_quarantined_image_is_not_pending(self):
        f = upload(self.user, "a.jpg")
        FileScan.objects.create(
            file=f,
            status=FileScan.Status.INFECTED,
            content_hash=f.content_hash,
            scanned_at=timezone.now(),
        )

        self.assertEqual(self._pending(), set())

    def test_row_from_an_older_reader_is_pending(self):
        for older in (None, ANALYSIS_VERSIONS[MediaItem.MediaType.PHOTO] - 1):
            with self.subTest(analysis_version=older):
                f = upload(self.user, f"{older}.jpg")
                analyze_media(f)
                MediaItem.objects.filter(file=f).update(analysis_version=older)

                self.assertEqual(self._pending(), {f.pk})

                analyze_media(f)
                self.assertEqual(self._pending(), set())

    def test_video_row_from_an_older_reader_is_pending(self):
        older = ANALYSIS_VERSIONS[MediaItem.MediaType.VIDEO] - 1
        for version in (None, older):
            with self.subTest(analysis_version=version):
                f = make_video(self.user, f"{version}.webm", None)
                MediaItem.objects.filter(file=f).update(analysis_version=version)

                self.assertIn(f.pk, self._pending())

    def test_reanalyze_takes_every_image(self):
        f = upload(self.user, "a.jpg")
        analyze_media(f)

        self.assertEqual(self._pending(reanalyze=True), {f.pk})


class AnalyzeVideoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="dave", password="p")

    def tearDown(self):
        cache.clear()

    def _video(self, name="clip_iphone.mov", data=None):
        return upload(self.user, name, clip_bytes(name) if data is None else data)

    @requires_ffmpeg
    def test_writes_recording_date_size_camera_and_place(self):
        f = self._video()

        item = analyze_media(f)

        self.assertEqual(item.media_type, MediaItem.MediaType.VIDEO)
        self.assertEqual(item.taken_at, datetime(2024, 7, 14, 10, 30, 1, tzinfo=UTC))
        self.assertEqual((item.width, item.height), (54, 96))
        self.assertEqual((item.latitude, item.longitude), (48.8584, 2.2945))
        self.assertEqual((item.camera_make, item.camera_model), ("Apple", "iPhone 15"))
        self.assertEqual(item.content_hash, f.content_hash)

    @requires_ffmpeg
    def test_a_file_ffprobe_cannot_read_gets_an_empty_row(self):
        f = self._video("broken.mp4", b"\x00\x00\x00\x18ftypmp42 truncated")
        File.objects.filter(pk=f.pk).update(type="mp4")
        f.refresh_from_db()

        with self.assertLogs("workspace.photos.services.analysis", "INFO"):
            item = analyze_media(f)

        self.assertEqual(item.media_type, MediaItem.MediaType.VIDEO)
        self.assertIsNone(item.taken_at)
        self.assertIsNone(item.width)
        self.assertEqual(
            item.analysis_version, ANALYSIS_VERSIONS[MediaItem.MediaType.VIDEO]
        )

    def test_a_video_keeps_nothing_of_the_photo_it_replaced(self):
        f = upload(self.user, "a.jpg", _shot_jpeg())
        analyze_media(f)
        update_content(f, ContentFile(clip_bytes("clip.webm"), name="a.jpg"))
        f.refresh_from_db()

        with patch("workspace.files.services.ffmpeg.FFPROBE", None):
            with self.assertLogs("workspace.photos.services.analysis", "INFO"):
                item = analyze_media(f)

        self.assertEqual(item.lens_model, "")
        self.assertIsNone(item.f_number)
        self.assertIsNone(item.iso)
        self.assertIsNone(item.flash_fired)
        self.assertIsNone(item.latitude)
        self.assertIsNone(item.altitude)

    @patch("workspace.files.services.ffmpeg.FFPROBE", None)
    def test_without_a_recording_date_the_name_dates_the_video(self):
        f = self._video("VID_20240714_103001.webm", clip_bytes("clip.webm"))

        with self.assertLogs("workspace.photos.services.analysis", "INFO"):
            item = analyze_media(f)

        self.assertEqual(item.taken_at, datetime(2024, 7, 14, 10, 30, 1, tzinfo=UTC))
        self.assertTrue(item.taken_at_from_name)

    @patch("workspace.files.services.ffmpeg.FFPROBE", None)
    def test_without_ffprobe_the_video_goes_to_undated(self):
        f = self._video()

        with self.assertLogs("workspace.photos.services.analysis", "INFO"):
            item = analyze_media(f)

        self.assertEqual(item.media_type, MediaItem.MediaType.VIDEO)
        self.assertIsNone(item.taken_at)
        self.assertEqual(self._pending(), set())

    def test_missing_blob_writes_nothing(self):
        f = self._video()
        f.content.storage.delete(f.content.name)

        with self.assertLogs("workspace.photos.services.analysis", "WARNING"):
            self.assertIsNone(analyze_media(f))
        self.assertFalse(MediaItem.objects.exists())

    def test_a_photo_replaced_by_a_video_becomes_a_video(self):
        f = upload(self.user, "a.jpg", jpeg_bytes(taken="2024:07:14 18:32:05"))
        analyze_media(f)
        update_content(f, ContentFile(clip_bytes("clip.webm"), name="a.jpg"))
        f.refresh_from_db()

        with patch("workspace.files.services.ffmpeg.FFPROBE", None):
            with self.assertLogs("workspace.photos.services.analysis", "INFO"):
                item = analyze_media(f)

        self.assertEqual(item.media_type, MediaItem.MediaType.VIDEO)
        self.assertIsNone(item.taken_at)
        self.assertIsNone(item.width)

    def test_videos_are_pending_until_analyzed(self):
        f = self._video()

        self.assertEqual(self._pending(), {f.pk})

    def test_an_audio_recording_in_a_video_container_is_not_a_video(self):
        f = self._video("clip.webm")
        File.objects.filter(pk=f.pk).update(viewer="audio")
        f.refresh_from_db()

        self.assertFalse(is_media_candidate(f))
        self.assertIsNone(analyze_media(f))
        self.assertEqual(self._pending(), set())

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantined_file_is_never_read(self):
        f = self._video()
        FileScan.objects.create(
            file=f,
            status=FileScan.Status.INFECTED,
            content_hash=f.content_hash,
            scanned_at=timezone.now(),
        )

        with patch("workspace.photos.services.video.read_metadata") as read:
            self.assertIsNone(analyze_media(f))
        read.assert_not_called()

    def _pending(self):
        return set(pending_media_qs().values_list("pk", flat=True))


class LibraryExtensionsTests(TestCase):
    def test_every_format_the_library_reads_and_nothing_else(self):
        extensions = library_extensions()

        for extension in (
            "jpg",
            "heic",
            "avif",
            "jxl",
            "nef",
            "dng",
            "cr3",
            "mov",
            "mp4",
        ):
            with self.subTest(extension):
                self.assertIn(extension, extensions)
        # A vector drawing has no capture date.
        self.assertNotIn("svg", extensions)
