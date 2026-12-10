"""Taking the file tree from one backend to the other, each with its layout."""

import io
import os
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management import call_command
from django.test import TestCase, override_settings

from workspace.common.storage.facade import BlobStorage
from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.common.tests.s3 import S3TestMixin, s3_storages
from workspace.files.models import File
from workspace.files.services import trash, tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.storage_migration import copy_tree, repoint
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.tests.object_storage import OPAQUE_KEY, ObjectStorageTestCase

BLOBS = "workspace.common.storage.facade.BlobStorage"


def disk_storages(location):
    """``STORAGES`` with both aliases on a directory, as the settings build them."""
    base = {"backend": "local", "location": location}
    return {
        "default": {"BACKEND": BLOBS, "OPTIONS": base},
        "files": {
            "BACKEND": BLOBS,
            "OPTIONS": {**base, "allow_overwrite": True, "verbatim_names": True},
        },
        "staticfiles": settings.STORAGES["staticfiles"],
    }


def verify():
    output = io.StringIO()
    call_command("verify_file_storage", stdout=output)
    return output.getvalue()


@tree_layout_only
class DiskToBucketTests(S3TestMixin, IsolatedMediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="alice")
        self.disk = storages["files"]
        self.bucket_storage = self.make_s3_storage(allow_overwrite=True)

    def upload(self, name, data, parent=None):
        return tree.create_file(
            self.user, name, parent=parent, content=ContentFile(data, name=name)
        )

    def migrate(self):
        result = copy_tree(self.disk, self.bucket_storage)
        repoint(self.bucket_storage)
        return result

    def in_the_bucket(self):
        return override_settings(STORAGES=s3_storages(self.bucket, self.s3_connection))

    def read(self, file_obj):
        file_obj.refresh_from_db()
        with self.bucket_storage.open(file_obj.content.name) as handle:
            return handle.read()

    def test_a_file_takes_an_opaque_key(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=docs)

        result = self.migrate()

        self.assertEqual(result.copied, 1)
        self.assertRegex(File.objects.get(pk=f.pk).content.name, OPAQUE_KEY)
        self.assertEqual(self.read(f), b"a")

    def test_the_bucket_holds_no_tree(self):
        docs = tree.create_folder(self.user, "Docs")
        tree.create_folder(self.user, "Empty", parent=docs)
        live = self.upload("a.txt", b"a", parent=docs)
        trashed = self.upload("b.txt", b"b")
        trash.soft_delete(trashed)

        self.migrate()

        names = File.objects.with_blob().values_list("content", flat=True)
        self.assertEqual(self.keys(), sorted(names))
        for key in self.keys():
            self.assertRegex(key, OPAQUE_KEY)
        self.assertEqual(self.read(live), b"a")
        self.assertEqual(self.read(trashed), b"b")

    def test_the_instance_stays_on_the_disk_until_the_rows_are_repointed(self):
        f = self.upload("a.txt", b"a")

        copy_tree(self.disk, self.bucket_storage)

        f.refresh_from_db()
        self.assertEqual(f.content.name, "files/users/alice/a.txt")
        with f.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"a")

    def test_a_dry_run_writes_nothing(self):
        self.upload("a.txt", b"a")

        result = copy_tree(self.disk, self.bucket_storage, dry_run=True)

        self.assertEqual(result.copied, 1)
        self.assertEqual(self.keys(), [])

    def test_a_second_run_copies_only_what_changed(self):
        f = self.upload("a.txt", b"a")
        g = self.upload("b.txt", b"b")
        # Last written an hour ago, like blobs nobody edits while the copy runs.
        an_hour_ago = time.time() - 3600
        for name in ("a.txt", "b.txt"):
            path = Path(self.media_root, "files", "users", "alice", name)
            os.utime(path, (an_hour_ago, an_hour_ago))
        copy_tree(self.disk, self.bucket_storage)

        again = copy_tree(self.disk, self.bucket_storage)
        self.assertEqual((again.copied, again.skipped), (0, 2))

        update_content(g, ContentFile(b"edited", name="b.txt"))
        caught_up = copy_tree(self.disk, self.bucket_storage)
        self.assertEqual((caught_up.copied, caught_up.skipped), (1, 1))

        repoint(self.bucket_storage)
        self.assertEqual(self.read(f), b"a")
        self.assertEqual(self.read(g), b"edited")

    def test_a_run_after_the_switch_has_nothing_to_do(self):
        f = self.upload("a.txt", b"a")
        self.migrate()
        key = File.objects.get(pk=f.pk).content.name

        again = self.migrate()

        self.assertEqual((again.copied, again.missing, again.failed), (0, [], []))
        self.assertEqual(File.objects.get(pk=f.pk).content.name, key)

    def test_a_file_written_in_the_bucket_since_keeps_its_key(self):
        f = self.upload("a.txt", b"a")
        self.migrate()
        with self.in_the_bucket():
            with self.captureOnCommitCallbacks(execute=True):
                update_content(
                    File.objects.get(pk=f.pk), ContentFile(b"newer", name="a.txt")
                )
        written = File.objects.get(pk=f.pk).content.name

        again = self.migrate()

        self.assertEqual(again.missing, [])
        self.assertEqual(File.objects.get(pk=f.pk).content.name, written)
        self.assertEqual(self.read(f), b"newer")

    def test_a_file_whose_blob_is_gone_is_reported(self):
        f = self.upload("a.txt", b"a")
        self.disk.delete(f.content.name)

        result = copy_tree(self.disk, self.bucket_storage)

        self.assertEqual(result.missing, [f"{f.pk} files/users/alice/a.txt"])
        self.assertEqual(self.keys(), [])

    def test_the_app_runs_on_the_bucket_afterwards(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=docs)
        self.migrate()
        before = self.keys()

        with self.in_the_bucket():
            tree.rename(File.objects.get(pk=docs.pk), "Archive")
            f.refresh_from_db()
            with f.content.open("rb") as handle:
                self.assertEqual(handle.read(), b"a")
            output = verify()

        self.assertEqual(self.keys(), before)
        self.assertIn("0 file(s) whose blob is missing", output)
        self.assertIn("0 blob(s) no file points at", output)


class BucketToDiskTests(ObjectStorageTestCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory(prefix="workspace-test-disk-")
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.disk = BlobStorage(location=self.root, allow_overwrite=True)
        self.bucket_storage = storages["files"]

    def migrate(self):
        result = copy_tree(self.bucket_storage, self.disk)
        repoint(self.disk)
        return result

    def on_the_disk(self):
        return override_settings(STORAGES=disk_storages(self.root))

    def on_disk(self, file_obj):
        """Where the row says its blob is, and the bytes the disk holds there."""
        file_obj.refresh_from_db()
        with self.disk.open(file_obj.content.name) as handle:
            return file_obj.content.name, handle.read()

    def test_a_file_lands_at_its_tree_path(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=docs)
        in_the_bucket = self.keys()

        self.migrate()

        self.assertEqual(self.on_disk(f), ("files/users/alice/Docs/a.txt", b"a"))
        self.assertEqual(self.keys(), in_the_bucket)

    def test_a_folder_gets_its_directory(self):
        docs = tree.create_folder(self.user, "Docs")
        tree.create_folder(self.user, "Empty", parent=docs)

        self.migrate()

        self.assertTrue(self.disk.is_dir("files/users/alice/Docs/Empty"))

    def test_a_trashed_file_lands_in_a_trash_directory_of_its_own(self):
        f = self.upload("a.txt", b"a")
        trash.soft_delete(f)

        self.migrate()

        self.assertEqual(self.on_disk(f), (f"trash/users/alice/{f.pk}/a.txt", b"a"))

    def test_what_was_trashed_with_its_folder_rides_inside_it(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=tree.create_folder(self.user, "In", docs))
        trash.soft_delete(docs)

        self.migrate()

        inside = f"trash/users/alice/{docs.pk}/Docs/In"
        self.assertEqual(self.on_disk(f), (f"{inside}/a.txt", b"a"))
        self.assertTrue(self.disk.is_dir(inside))

    def test_a_file_trashed_before_its_folder_keeps_a_directory_of_its_own(self):
        """As on a disk, where the folder's trip to the trash did not carry
        it: the file that took its name since rides inside the folder."""
        docs = tree.create_folder(self.user, "Docs")
        first = self.upload("a.txt", b"first", parent=docs)
        trash.soft_delete(first)
        second = self.upload("a.txt", b"second", parent=docs)
        trash.soft_delete(docs)

        self.migrate()

        self.assertEqual(
            self.on_disk(first), (f"trash/users/alice/{first.pk}/a.txt", b"first")
        )
        self.assertEqual(
            self.on_disk(second),
            (f"trash/users/alice/{docs.pk}/Docs/a.txt", b"second"),
        )

    def test_the_app_runs_on_the_disk_afterwards(self):
        docs = tree.create_folder(self.user, "Docs")
        tree.create_folder(self.user, "Empty", parent=docs)
        live = self.upload("a.txt", b"a", parent=docs)
        old = tree.create_folder(self.user, "Old")
        trashed = self.upload("b.txt", b"b", parent=old)
        trash.soft_delete(old)
        self.migrate()

        with self.on_the_disk():
            output = verify()
            with self.captureOnCommitCallbacks(execute=True):
                trash.restore(File.objects.get(pk=old.pk))
                tree.rename(File.objects.get(pk=docs.pk), "Archive")

        self.assertIn("0 file(s) whose blob is missing", output)
        self.assertIn("0 blob(s) off their file's tree path", output)
        self.assertIn("0 folder(s) without a directory", output)
        self.assertIn("0 blob(s) no file points at", output)
        self.assertEqual(self.on_disk(trashed), ("files/users/alice/Old/b.txt", b"b"))
        self.assertEqual(self.on_disk(live), ("files/users/alice/Archive/a.txt", b"a"))

    def test_an_older_version_the_disk_kept_is_replaced(self):
        f = self.upload("a.txt", b"written in the bucket")
        self.disk.save("files/users/alice/a.txt", ContentFile(b"older"))
        a_day_ago = time.time() - 86400
        os.utime(Path(self.root, "files", "users", "alice", "a.txt"), (a_day_ago,) * 2)

        result = self.migrate()

        self.assertEqual(result.strays, [])
        self.assertEqual(
            self.on_disk(f), ("files/users/alice/a.txt", b"written in the bucket")
        )

    def test_what_the_disk_holds_that_no_file_names_is_reported(self):
        """The sync adopts what it finds in the tree: a file renamed or
        deleted since an older copy was made would come back."""
        self.upload("a.txt", b"a")
        self.disk.save("files/users/alice/gone.txt", ContentFile(b"stale"))
        self.disk.save("trash/users/alice/x/old.txt", ContentFile(b"stale"))

        result = copy_tree(self.bucket_storage, self.disk)

        self.assertEqual(
            result.strays,
            ["files/users/alice/gone.txt", "trash/users/alice/x/old.txt"],
        )

    def test_a_run_after_the_switch_has_nothing_to_do(self):
        f = self.upload("a.txt", b"a")
        self.migrate()

        again = self.migrate()

        self.assertEqual((again.copied, again.missing, again.strays), (0, [], []))
        self.assertEqual(self.on_disk(f), ("files/users/alice/a.txt", b"a"))
