import io
import os
import time
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from workspace.common.storage.facade import BlobStorage
from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.common.tests.s3 import ON_OBJECT_STORAGE, S3TestMixin
from workspace.files.models import File
from workspace.files.services import tree
from workspace.photos.services.album_renditions import renditions_dir
from workspace.photos.services.photo_embeddings import frame_path


class CopyBlobsTestCase(S3TestMixin, IsolatedMediaRootMixin, TestCase):
    """The command between the disk the tests run on and a bucket."""

    def setUp(self):
        super().setUp()
        if ON_OBJECT_STORAGE:
            self.skipTest("moves an instance off the disk the suite is not on")
        self.local = storages["default"]
        self.bucket_storage = self.make_s3_storage()
        backends = {
            "local": {"backend": "local"},
            "s3": {"backend": "s3", "bucket": self.bucket, **self.s3_connection},
        }
        override = override_settings(BLOB_BACKENDS=backends)
        override.enable()
        self.addCleanup(override.disable)

    def save_local(self, name, data):
        """Save *name* on disk as last written an hour ago, like a blob nobody
        is editing while the copy runs."""
        self.local.save(name, ContentFile(data))
        an_hour_ago = time.time() - 3600
        os.utime(Path(self.media_root, name), (an_hour_ago, an_hour_ago))

    def copy(self, *args):
        output = io.StringIO()
        call_command("copy_blobs", *args, stdout=output, stderr=io.StringIO())
        return output.getvalue()


class CopyBlobsTests(CopyBlobsTestCase):
    def test_disk_to_bucket_copies_the_blobs_and_nothing_else(self):
        self.local.save("chat/conv/a.txt", ContentFile(b"a"))
        self.local.make_dir("chat/empty")
        self.local.save("thumbnails/b.webp", ContentFile(b"bb"))
        # What MEDIA_ROOT holds besides blobs: the database, the model weights.
        Path(self.media_root, "db.sqlite3").write_bytes(b"sqlite")
        Path(self.media_root, "models").mkdir()
        Path(self.media_root, "models", "weights.onnx").write_bytes(b"weights")

        output = self.copy("--to", "s3")

        keys = self.keys()
        self.assertIn("chat/conv/a.txt", keys)
        self.assertIn("chat/empty/", keys)
        self.assertIn("thumbnails/b.webp", keys)
        self.assertFalse([key for key in keys if key.startswith(("db.", "models"))])
        self.assertIn("Copied 2 blob(s), 3 bytes, from local to s3", output)

    def test_album_renditions_are_copied_too(self):
        rendition = f"{renditions_dir('3f1c')}/abc.webp"
        self.local.save(rendition, ContentFile(b"preview"))

        self.copy("--to", "s3")

        self.assertIn(rendition, self.keys())

    def test_video_frames_are_copied_too(self):
        frame = frame_path("3f1c", "9a2b")
        self.local.save(frame, ContentFile(b"frame"))

        self.copy("--to", "s3")

        self.assertIn(frame, self.keys())

    def test_a_second_run_copies_nothing_again(self):
        self.save_local("chat/conv/a.txt", b"a")
        self.copy("--to", "s3")

        output = self.copy("--to", "s3")

        self.assertIn("Copied 0 blob(s)", output)
        self.assertIn("1 already there", output)

    def test_a_blob_that_changed_size_is_copied_again(self):
        self.local.save("chat/conv/a.txt", ContentFile(b"a"))
        self.copy("--to", "s3")
        self.local.delete("chat/conv/a.txt")
        self.local.save("chat/conv/a.txt", ContentFile(b"longer"))

        self.copy("--to", "s3")

        with self.bucket_storage.open("chat/conv/a.txt") as handle:
            self.assertEqual(handle.read(), b"longer")

    def test_an_edit_that_kept_the_size_is_copied_back(self):
        """Back to the disk after a while on the bucket: the stale copy left
        on disk is the same size as the edited blob, and older."""
        self.save_local("chat/conv/a.txt", b"draft")
        self.copy("--to", "s3")
        self.bucket_storage.replace("chat/conv/a.txt", ContentFile(b"final"))

        self.copy("--to", "local")

        with self.local.open("chat/conv/a.txt") as handle:
            self.assertEqual(handle.read(), b"final")

    def test_bucket_to_disk(self):
        self.bucket_storage.save("chat/conv/a.txt", ContentFile(b"a"))
        self.bucket_storage.make_dir("chat/empty")

        self.copy("--to", "local")

        with self.local.open("chat/conv/a.txt") as handle:
            self.assertEqual(handle.read(), b"a")
        self.assertTrue(self.local.is_dir("chat/empty"))

    def test_a_dry_run_writes_nothing(self):
        self.local.save("chat/conv/a.txt", ContentFile(b"a"))

        output = self.copy("--to", "s3", "--dry-run")

        self.assertEqual(self.keys(), [])
        self.assertIn("Would copy 1 blob(s)", output)

    def test_a_backend_that_is_not_configured(self):
        with (
            override_settings(BLOB_BACKENDS={"local": {"backend": "local"}}),
            self.assertRaises(CommandError),
        ):
            self.copy("--to", "s3")


class CopyFileTreeTests(CopyBlobsTestCase):
    """The file tree goes to the layout of the destination, and the files
    follow once told to."""

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="alice")
        docs = tree.create_folder(self.user, "Docs")
        self.file = tree.create_file(
            self.user, "a.txt", parent=docs, content=ContentFile(b"a", name="a.txt")
        )

    def key(self):
        return File.objects.get(pk=self.file.pk).content.name

    def test_a_copy_leaves_the_files_on_the_disk(self):
        output = self.copy("--to", "s3")

        self.assertEqual(self.key(), "files/users/alice/Docs/a.txt")
        self.assertEqual(self.keys(), [f"blobs/{self.file.pk}"])
        self.assertIn("run again with --switch", output)

    def test_no_tree_path_reaches_the_bucket(self):
        self.copy("--to", "s3", "--switch")

        self.assertFalse(
            [key for key in self.keys() if key.startswith(("files/", "trash/"))]
        )

    def test_the_switch_points_the_files_at_the_bucket(self):
        output = self.copy("--to", "s3", "--switch")

        self.assertEqual(self.key(), f"blobs/{self.file.pk}")
        with self.bucket_storage.open(self.key()) as handle:
            self.assertEqual(handle.read(), b"a")
        self.assertIn("Pointed 1 file(s) at their blob on s3", output)
        self.assertIn("STORAGE_BACKEND=s3", output)

    def test_the_switch_back_puts_the_files_on_the_tree(self):
        self.copy("--to", "s3", "--switch")

        output = self.copy("--to", "local", "--switch")

        self.assertEqual(self.key(), "files/users/alice/Docs/a.txt")
        with self.local.open(self.key()) as handle:
            self.assertEqual(handle.read(), b"a")
        self.assertIn("Pointed 1 file(s) at their blob on local", output)

    def test_a_switch_has_no_dry_run(self):
        with self.assertRaises(CommandError):
            self.copy("--to", "s3", "--switch", "--dry-run")

        self.assertEqual(self.key(), "files/users/alice/Docs/a.txt")

    def test_a_disk_holding_files_no_row_names_is_not_switched_to(self):
        """The sync would take each for a new file."""
        self.copy("--to", "s3", "--switch")
        self.local.save("files/users/alice/Docs/gone.txt", ContentFile(b"stale"))

        with self.assertRaises(CommandError):
            self.copy("--to", "local", "--switch")

        self.assertEqual(self.key(), f"blobs/{self.file.pk}")

    def test_a_blob_that_could_not_be_copied_keeps_the_files_where_they_are(self):
        with (
            mock.patch.object(
                BlobStorage, "replace", side_effect=OSError("the store is down")
            ),
            self.assertRaises(CommandError),
        ):
            self.copy("--to", "s3", "--switch")

        self.assertEqual(self.key(), "files/users/alice/Docs/a.txt")
