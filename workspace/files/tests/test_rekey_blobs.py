"""Moving the blobs a bucket holds under tree paths to opaque keys."""

import io
from unittest import mock

from django.core.files.storage import storages
from django.core.management import CommandError, call_command
from django.test import TestCase

from workspace.files.models import File
from workspace.files.services import trash, tree
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.tests.object_storage import OPAQUE_KEY, ObjectStorageTestCase


def rekey(*args):
    output = io.StringIO()
    call_command("rekey_blobs", *args, stdout=output, stderr=io.StringIO())
    return output.getvalue()


class RekeyBlobsTests(ObjectStorageTestCase):
    def test_a_blob_under_a_tree_path_gets_an_opaque_key(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.written_under_the_tree_layout("a.txt", b"a", parent=docs)

        output = rekey()

        self.assertRegex(self.key_of(f), OPAQUE_KEY)
        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"a")
        self.assertIn("Moved 1 blob(s)", output)

    def test_a_trashed_file_s_blob_is_moved_too(self):
        f = self.written_under_the_tree_layout("a.txt", b"a")
        trash.soft_delete(f)

        rekey()

        self.assertRegex(self.key_of(f), OPAQUE_KEY)
        self.assertEqual(self.read(f), b"a")

    def test_a_blob_under_an_opaque_key_stays(self):
        f = self.upload("a.txt", b"a")
        key = f.content.name

        output = rekey()

        self.assertEqual(self.key_of(f), key)
        self.assertEqual(self.keys(), [key])
        self.assertIn("Moved 0 blob(s)", output)

    def test_the_markers_of_directories_left_empty_go(self):
        f = self.written_under_the_tree_layout("a.txt", b"a")
        for marker in ("files/users/alice/", "files/users/alice/Docs/", "trash/"):
            self.s3.put_object(Bucket=self.bucket, Key=marker, Body=b"")

        rekey()

        self.assertEqual(self.keys(), [self.key_of(f)])

    def test_a_blob_no_file_names_stays_with_its_directory(self):
        stray = "files/users/alice/Docs/stray.txt"
        self.s3.put_object(Bucket=self.bucket, Key=stray, Body=b"x")
        self.s3.put_object(Bucket=self.bucket, Key="files/users/alice/Docs/", Body=b"")

        rekey()

        self.assertEqual(self.keys(), ["files/users/alice/Docs/", stray])

    def test_a_file_written_meanwhile_is_left_to_that_write(self):
        f = self.written_under_the_tree_layout("a.txt", b"old")
        newer = self.upload("b.txt", b"new").content.name
        backend = storages["files"].backend
        relocate = backend.relocate

        def written_once_copied(source, destination):
            relocation = relocate(source, destination)
            File.objects.filter(pk=f.pk).update(content=newer)
            return relocation

        with mock.patch.object(backend, "relocate", written_once_copied):
            output = rekey()

        self.assertEqual(self.key_of(f), newer)
        # The copy went, the original is that write's to drop.
        self.assertEqual(self.keys(), sorted([newer, "files/users/alice/a.txt"]))
        self.assertIn("1 changed meanwhile", output)

    def test_a_file_whose_blob_is_gone_fails_the_run_after_the_others(self):
        kept = self.written_under_the_tree_layout("kept.txt", b"kept")
        lost = self.written_under_the_tree_layout("lost.txt", b"lost")
        self.s3.delete_object(Bucket=self.bucket, Key="files/users/alice/lost.txt")

        with self.assertRaises(CommandError):
            rekey()

        self.assertRegex(self.key_of(kept), OPAQUE_KEY)
        self.assertEqual(self.key_of(lost), "files/users/alice/lost.txt")

    def test_a_dry_run_moves_nothing(self):
        f = self.written_under_the_tree_layout("a.txt", b"a")

        output = rekey("--dry-run")

        self.assertEqual(self.key_of(f), "files/users/alice/a.txt")
        self.assertIn("Would move 1 blob(s)", output)


@tree_layout_only
class RekeyBlobsOnDiskTests(TestCase):
    def test_a_storage_that_mirrors_the_tree_refuses(self):
        with self.assertRaises(CommandError):
            rekey()
