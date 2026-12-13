import io
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import imagecodecs
import numpy
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone
from PIL import ExifTags, Image
from rest_framework.test import APIClient

from workspace.files.actions import ActionRegistry
from workspace.files.models import File, FileShare, UserStorageQuota
from workspace.files.queries import FilePermission
from workspace.files.services import tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.jpeg_xl import NotTranscodable, transcode_jpeg
from workspace.files.services.locking import StaleContent
from workspace.files.services.optimization import converted_name, optimize_item
from workspace.files.services.refusals import Refusal, Refused
from workspace.files.services.transfers import Outcome
from workspace.files.services.trash import restore, soft_delete
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.tests.operations import outcome_of, run_operation
from workspace.photos.services.exif import read_metadata

User = get_user_model()


def _exif():
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "Fujifilm"
    exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = (
        "2024:07:14 18:32:05"
    )
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = (48.0, 51.0, 30.0)
    gps[ExifTags.GPS.GPSLongitudeRef] = "E"
    gps[ExifTags.GPS.GPSLongitude] = (2.0, 21.0, 0.0)
    return exif


def _photo(*, exif=None):
    """A JPEG with some texture: a flat one is too small for JPEG XL to beat."""
    noise = numpy.random.default_rng(7).integers(0, 255, (240, 320, 3), "uint8")
    buffer = io.BytesIO()
    Image.fromarray(noise).save(
        buffer, format="JPEG", quality=90, exif=exif or Image.Exif()
    )
    return buffer.getvalue()


def _read(node):
    with node.content.open("rb") as stream:
        return stream.read()


class OptimizeFixture(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.folder = tree.create_folder(self.alice, "Holidays")
        self.original = _photo(exif=_exif())
        self.photo = self.add("beach.jpg", self.original)

    def tearDown(self):
        cache.clear()

    def add(self, name, body):
        return tree.create_file(
            self.alice, name, parent=self.folder, content=ContentFile(body, name=name)
        )

    def trashed(self):
        return File.objects.filter(parent=self.folder, deleted_at__isnull=False)


class OptimizeItemTests(OptimizeFixture):
    def test_the_jpeg_becomes_a_smaller_jpeg_xl_on_the_same_node(self):
        outcome = optimize_item(self.alice, self.photo)

        self.assertEqual(outcome, Outcome.DONE)
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual(node.name, "beach.jxl")
        self.assertEqual(node.type, "jxl")
        self.assertIsNone(node.deleted_at)
        data = _read(node)
        self.assertLess(len(data), len(self.original))
        self.assertEqual(node.size, len(data))
        self.assertEqual(imagecodecs.jpegxl_decode_jpeg(data), self.original)

    def test_the_original_waits_in_the_trash_under_its_own_name(self):
        original_hash = self.photo.content_hash

        optimize_item(self.alice, self.photo)

        (original,) = self.trashed()
        self.assertEqual(original.name, "beach.jpg")
        self.assertEqual(original.type, "jpeg")
        self.assertEqual(original.content_hash, original_hash)
        self.assertEqual(_read(original), self.original)

    def test_the_capture_date_camera_and_place_survive(self):
        optimize_item(self.alice, self.photo)

        metadata = read_metadata(io.BytesIO(_read(File.objects.get(pk=self.photo.pk))))
        self.assertEqual(metadata.camera_make, "Fujifilm")
        self.assertEqual(
            metadata.taken_at, datetime(2024, 7, 14, 18, 32, 5, tzinfo=UTC)
        )
        self.assertAlmostEqual(metadata.latitude, 48.858333, places=5)
        self.assertAlmostEqual(metadata.longitude, 2.35, places=5)

    def test_a_rotation_and_a_crop_stay_on_the_converted_photo(self):
        edit = {"rotation": 90, "crop": {"x": 0.1, "y": 0, "width": 0.8, "height": 1}}
        File.objects.filter(pk=self.photo.pk).update(image_edit=edit)
        self.photo.refresh_from_db()

        optimize_item(self.alice, self.photo)

        self.assertEqual(File.objects.get(pk=self.photo.pk).image_edit, edit)

    def test_the_shares_stay_with_the_node(self):
        FileShare.objects.create(
            file=self.photo,
            shared_by=self.alice,
            shared_with=self.bob,
            permission=FileShare.Permission.READ_ONLY,
        )

        optimize_item(self.alice, self.photo)

        self.assertTrue(
            FileShare.objects.filter(file=self.photo, shared_with=self.bob).exists()
        )

    def test_a_taken_name_gets_the_next_free_variant(self):
        self.add("beach.jxl", b"another file")

        optimize_item(self.alice, self.photo)

        self.assertEqual(File.objects.get(pk=self.photo.pk).name, "beach (Copy).jxl")

    def test_a_file_that_would_not_shrink_is_left_as_it_was(self):
        with patch(
            "workspace.files.services.conversions.transcode_jpeg",
            side_effect=lambda data: data + b"x",
        ):
            outcome = optimize_item(self.alice, self.photo)

        self.assertEqual(outcome, Outcome.SKIPPED)
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("beach.jpg", self.original))
        self.assertFalse(self.trashed().exists())

    def test_a_jpeg_libjxl_cannot_carry_over_is_refused_untouched(self):
        broken = self.add("broken.jpg", self.original[:200])
        File.objects.filter(pk=broken.pk).update(type="jpeg")
        broken.refresh_from_db()

        with self.assertRaises(Refused) as refused:
            optimize_item(self.alice, broken)

        self.assertEqual(refused.exception.reason, Refusal.NOT_CONVERTIBLE)
        self.assertEqual(File.objects.get(pk=broken.pk).name, "broken.jpg")
        self.assertFalse(self.trashed().exists())

    def test_a_file_locked_by_someone_else_is_refused(self):
        File.objects.filter(pk=self.photo.pk).update(
            locked_by=self.bob, lock_expires_at=timezone.now() + timedelta(hours=1)
        )
        self.photo.refresh_from_db()

        with self.assertRaises(Refused) as refused:
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.NOT_ALLOWED)

    def test_someone_the_file_is_shared_with_may_not_convert_it(self):
        FileShare.objects.create(
            file=self.photo,
            shared_by=self.alice,
            shared_with=self.bob,
            permission=FileShare.Permission.READ_WRITE,
        )

        with self.assertRaises(Refused) as refused:
            optimize_item(self.bob, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.NOT_ALLOWED)

    def test_a_write_landing_during_the_conversion_leaves_the_file_readable(self):
        real = transcode_jpeg

        def written_meanwhile(data):
            File.objects.filter(pk=self.photo.pk).update(content_hash="written")
            return real(data)

        with (
            patch(
                "workspace.files.services.conversions.transcode_jpeg",
                side_effect=written_meanwhile,
            ),
            self.assertRaises(Refused) as refused,
        ):
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.STALE)
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual(node.name, "beach.jpg")
        # Its bytes are where its row says, not moved by a rename rolled back.
        self.assertEqual(_read(node), self.original)
        self.assertFalse(self.trashed().exists())

    def _during_conversion(self, meanwhile):
        real = transcode_jpeg

        def converting(data):
            meanwhile()
            return real(data)

        return patch(
            "workspace.files.services.conversions.transcode_jpeg",
            side_effect=converting,
        )

    def test_a_rename_during_the_conversion_moves_no_one_elses_bytes(self):
        def renamed_and_name_taken():
            tree.rename(
                File.objects.get(pk=self.photo.pk), "sunset.jpg", acting_user=self.alice
            )
            self.add("beach.jpg", b"someone else's photo")

        with self._during_conversion(renamed_and_name_taken):
            optimize_item(self.alice, self.photo)

        newcomer = File.objects.get(
            parent=self.folder, name="beach.jpg", deleted_at__isnull=True
        )
        self.assertEqual(_read(newcomer), b"someone else's photo")
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual(node.name, "sunset.jxl")
        self.assertEqual(imagecodecs.jpegxl_decode_jpeg(_read(node)), self.original)
        (copy,) = self.trashed()
        self.assertEqual((copy.name, _read(copy)), ("sunset.jpg", self.original))

    def test_a_photo_trashed_during_the_conversion_stays_as_it_was(self):
        def trashed():
            soft_delete(File.objects.get(pk=self.photo.pk), acting_user=self.alice)

        with self._during_conversion(trashed), self.assertRaises(Refused) as refused:
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.NOT_ALLOWED)
        (node,) = self.trashed()
        self.assertEqual(node.pk, self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("beach.jpg", self.original))

    def test_a_write_that_fails_puts_the_file_back(self):
        with (
            patch(
                "workspace.files.services.content_writes.clear_failures",
                side_effect=RuntimeError("database gone"),
            ),
            self.assertRaises(RuntimeError),
        ):
            optimize_item(self.alice, self.photo)

        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("beach.jpg", self.original))
        self.assertFalse(self.trashed().exists())

    def test_a_write_landing_once_renamed_keeps_both_versions(self):
        from workspace.files.services import content_writes

        def someone_writes_first(node, content, **kwargs):
            content_writes.update_content(
                File.objects.get(pk=node.pk),
                ContentFile(b"someone else's photo", name=node.name),
            )
            return content_writes.update_content(node, content, **kwargs)

        with (
            patch(
                "workspace.files.services.optimization.update_content",
                side_effect=someone_writes_first,
            ),
            self.assertRaises(Refused) as refused,
        ):
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.STALE)
        # The file holds what was written since, and the original still waits.
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual(
            (node.name, _read(node)), ("beach.jxl", b"someone else's photo")
        )
        (copy,) = self.trashed()
        self.assertEqual((copy.name, _read(copy)), ("beach.jpg", self.original))

    def test_a_write_refused_once_renamed_puts_the_file_back(self):
        with (
            patch(
                "workspace.files.services.optimization.update_content",
                side_effect=StaleContent("written"),
            ),
            self.assertRaises(Refused) as refused,
        ):
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.STALE)
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("beach.jpg", self.original))
        self.assertFalse(self.trashed().exists())

    def test_a_photo_trashed_before_its_bytes_are_written_is_put_back(self):
        """The write refuses a file in the trash; the rename and the copy made
        ahead of it are undone all the same, so the trash holds the photo as
        it was and nothing of the conversion."""
        real = update_content

        def trashed_then_written(node, *args, **kwargs):
            soft_delete(File.objects.get(pk=node.pk), acting_user=self.alice)
            return real(node, *args, **kwargs)

        with (
            patch(
                "workspace.files.services.optimization.update_content",
                side_effect=trashed_then_written,
            ),
            self.assertRaises(Refused) as refused,
        ):
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.STALE)
        (node,) = self.trashed()
        self.assertEqual(node.pk, self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("beach.jpg", self.original))

    def test_a_copy_restored_before_the_take_back_is_left_alone(self):
        def restored_then_refused(*args, **kwargs):
            (copy,) = self.trashed()
            restore(copy, acting_user=self.alice)
            tree.rename(copy, "recovered.jpg", acting_user=self.alice)
            raise StaleContent("written")

        with (
            patch(
                "workspace.files.services.optimization.update_content",
                side_effect=restored_then_refused,
            ),
            self.assertRaises(Refused),
        ):
            optimize_item(self.alice, self.photo)

        recovered = File.objects.get(parent=self.folder, name="recovered.jpg")
        self.assertIsNone(recovered.deleted_at)
        self.assertEqual(_read(recovered), self.original)

    def test_a_copy_restored_and_trashed_again_is_left_alone(self):
        def restored_then_refused(*args, **kwargs):
            (copy,) = self.trashed()
            restore(copy, acting_user=self.alice)
            tree.rename(copy, "recovered.jpg", acting_user=self.alice)
            soft_delete(copy, acting_user=self.alice)
            raise StaleContent("written")

        with (
            patch(
                "workspace.files.services.optimization.update_content",
                side_effect=restored_then_refused,
            ),
            self.assertRaises(Refused),
        ):
            optimize_item(self.alice, self.photo)

        # Someone's file in the trash, not the conversion's copy any more.
        (recovered,) = self.trashed()
        self.assertEqual(
            (recovered.name, _read(recovered)), ("recovered.jpg", self.original)
        )

    @tree_layout_only
    def test_bytes_another_file_put_at_the_old_path_are_not_converted(self):
        # Loaded before the rename, as the operation runner holds it.
        loaded = File.objects.get(pk=self.photo.pk)
        tree.rename(self.photo, "sunset.jpg", acting_user=self.alice)
        newcomer_bytes = _photo()
        newcomer = self.add("beach.jpg", newcomer_bytes)

        with self.assertRaises(Refused) as refused:
            optimize_item(self.alice, loaded)

        self.assertEqual(refused.exception.reason, Refusal.STALE)
        node = File.objects.get(pk=self.photo.pk)
        self.assertEqual((node.name, _read(node)), ("sunset.jpg", self.original))
        self.assertEqual(_read(File.objects.get(pk=newcomer.pk)), newcomer_bytes)
        self.assertFalse(self.trashed().exists())

    def test_a_file_whose_bytes_are_gone_is_refused(self):
        self.photo.content.storage.delete(self.photo.content.name)

        with self.assertRaises(Refused) as refused:
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.NO_CONTENT)
        self.assertEqual(File.objects.get(pk=self.photo.pk).name, "beach.jpg")

    def test_a_full_quota_refuses_the_conversion_before_anything_changes(self):
        UserStorageQuota.objects.create(user=self.alice, quota_bytes=len(self.original))

        with self.assertRaises(Refused) as refused:
            optimize_item(self.alice, self.photo)

        self.assertEqual(refused.exception.reason, Refusal.QUOTA)
        self.assertEqual(File.objects.get(pk=self.photo.pk).name, "beach.jpg")
        self.assertFalse(self.trashed().exists())


class ConvertedNameTests(TestCase):
    def test_the_extension_is_swapped(self):
        self.assertEqual(converted_name("IMG_0042.JPG", "jxl"), "IMG_0042.jxl")

    def test_a_name_without_extension_gains_one(self):
        self.assertEqual(converted_name("scan", "jxl"), "scan.jxl")

    def test_a_dotfile_keeps_its_name(self):
        self.assertEqual(converted_name(".jpg", "jxl"), ".jpg.jxl")


class OptimizeActionTests(OptimizeFixture):
    def ids(self, node, permission, user=None):
        actions = ActionRegistry.get_available_actions(
            user or self.alice, node, permission=permission
        )
        return {action["id"] for action in actions}

    def test_offered_on_a_jpeg_its_owner_can_rename(self):
        self.assertIn("optimize", self.ids(self.photo, FilePermission.EDIT))

    def test_offered_on_a_selection(self):
        self.assertTrue(ActionRegistry.get("optimize").supports_bulk)

    def test_not_offered_on_what_no_conversion_takes(self):
        png = io.BytesIO()
        Image.new("RGB", (8, 8)).save(png, format="PNG")
        node = self.add("logo.png", png.getvalue())

        self.assertNotIn("optimize", self.ids(node, FilePermission.MANAGE))

    def test_not_offered_on_a_row_of_unknown_size(self):
        self.photo.size = None

        self.assertNotIn("optimize", self.ids(self.photo, FilePermission.MANAGE))

    def test_not_offered_on_a_row_not_hashed_yet(self):
        # Its rotation, its crop and what was derived from it are kept by
        # the hash of what was converted.
        self.photo.content_hash = ""

        self.assertNotIn("optimize", self.ids(self.photo, FilePermission.MANAGE))

    def test_not_offered_without_the_right_to_rename(self):
        self.assertNotIn("optimize", self.ids(self.photo, FilePermission.WRITE))

    def test_not_offered_in_the_trash(self):
        self.photo.deleted_at = timezone.now()

        self.assertNotIn("optimize", self.ids(self.photo, FilePermission.MANAGE))

    def test_not_offered_while_someone_else_holds_the_lock(self):
        self.photo.locked_by = self.bob
        self.photo.lock_expires_at = timezone.now() + timedelta(hours=1)

        self.assertNotIn("optimize", self.ids(self.photo, FilePermission.MANAGE))
        self.assertIn(
            "optimize", self.ids(self.photo, FilePermission.MANAGE, user=self.bob)
        )


class OptimizeOperationTests(OptimizeFixture):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.alice)

    def test_a_selection_is_converted_by_an_operation(self):
        text = self.add("notes.txt", b"hello")

        response = run_operation(self.client, "optimize", [self.photo, text])

        self.assertEqual(response.status_code, 202)
        counts, errors = outcome_of(response)
        self.assertEqual(counts, {"done": 1, "failed": 1})
        self.assertEqual(errors, [("notes.txt", "not_allowed")])
        self.assertEqual(File.objects.get(pk=self.photo.pk).name, "beach.jxl")

    def test_the_report_names_a_file_that_could_not_be_converted(self):
        with patch(
            "workspace.files.services.conversions.transcode_jpeg",
            side_effect=NotTranscodable("bad"),
        ):
            response = run_operation(self.client, "optimize", [self.photo])

        (error,) = response.json()["errors"]
        self.assertEqual(error["reason"], "not_convertible")
        self.assertEqual(error["message"], "This file cannot be converted.")


class ConversionListTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            User.objects.create_user(username="alice", password="pass")
        )

    def test_lists_what_each_conversion_does(self):
        response = self.client.get("/api/v1/files/conversions")

        self.assertEqual(response.status_code, 200)
        (jpeg,) = response.json()
        self.assertEqual(jpeg["id"], "jpeg_to_jpeg_xl")
        self.assertEqual(jpeg["types"], ["jpeg"])
        self.assertEqual(jpeg["extension"], "jxl")
        self.assertIn("without any loss of quality", jpeg["description"])

    def test_anonymous_callers_are_turned_away(self):
        self.assertIn(
            APIClient().get("/api/v1/files/conversions").status_code, (401, 403)
        )
