"""Moving the blobs a bucket holds under tree paths to opaque keys."""

import io
from datetime import timedelta
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from workspace.files.models import File
from workspace.files.services import relocations, trash, tree
from workspace.files.services.content_writes import update_content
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

    def test_a_file_written_before_its_turn_is_not_reported_missing(self):
        """The write gave it another blob and dropped the one the run read."""
        f = self.written_under_the_tree_layout("a.txt", b"old")
        newer = self.upload("b.txt", b"new").content.name
        backend = storages["files"].backend
        is_file = backend.is_file

        def written_first(name):
            if name == "files/users/alice/a.txt":
                self.s3.delete_object(Bucket=self.bucket, Key=name)
                File.objects.filter(pk=f.pk).update(content=newer)
            return is_file(name)

        with mock.patch.object(backend, "is_file", written_first):
            output = rekey()

        self.assertEqual(self.key_of(f), newer)
        self.assertIn("1 changed meanwhile", output)

    def test_an_original_the_store_would_not_delete_is_settled_later(self):
        f = self.written_under_the_tree_layout("a.txt", b"a")
        backend = storages["files"].backend

        with mock.patch.object(backend, "_delete_quietly", lambda keys, name: keys):
            output = rekey()

        self.assertRegex(self.key_of(f), OPAQUE_KEY)
        self.assertIn("1 original(s) could not be deleted", output)
        (entry,) = relocations.entries()
        self.assertEqual(
            (entry.source, entry.destination),
            ("files/users/alice/a.txt", self.key_of(f)),
        )

        later = timezone.now() + timedelta(seconds=5)
        relocations.settle_stale(older_than=timedelta(0), now=later)

        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"a")

    def test_an_original_left_behind_goes_though_its_file_was_written_since(self):
        """The row names neither side by the time the move is settled: what
        is left of a re-keyed blob is nobody's all the same."""
        f = self.written_under_the_tree_layout("a.txt", b"old")
        backend = storages["files"].backend
        with mock.patch.object(backend, "_delete_quietly", lambda keys, name: keys):
            rekey()
        with self.captureOnCommitCallbacks(execute=True):
            update_content(f, ContentFile(b"new", name="a.txt"))

        later = timezone.now() + timedelta(seconds=5)
        relocations.settle_stale(older_than=timedelta(0), now=later)

        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"new")

    def test_a_blob_two_files_name_goes_with_the_last_of_them(self):
        """What an older layout could leave: each gets a copy of its own, and
        the original stays until none of them names it."""
        first = self.written_under_the_tree_layout("a.txt", b"shared")
        second = tree.register_disk_file(
            self.user, "b.txt", None, "files/users/alice/a.txt", size=6
        )

        rekey()

        keys = {self.key_of(first), self.key_of(second)}
        self.assertEqual(len(keys), 2)
        self.assertEqual(self.keys(), sorted(keys))
        self.assertEqual(self.read(first), b"shared")
        self.assertEqual(self.read(second), b"shared")

    def test_a_move_that_went_through_leaves_no_journal_entry(self):
        self.written_under_the_tree_layout("a.txt", b"a")

        rekey()

        self.assertEqual(relocations.entries(), [])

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
