"""The journal of unfinished moves, and settling what a crash or a rollback left.

On a disk, where the storage mirrors the tree: a move is a rename, and a
rollback leaves the bytes at the destination. Object storage keeps its blobs
under opaque keys and moves nothing; what is left to settle there is a move
journaled before the bucket took that layout.
"""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files import tasks as files_tasks
from workspace.files.models import File
from workspace.files.services import disk_sync, relocations, tree
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.tests.object_storage import ObjectStorageTestCase

User = get_user_model()


class _RolledBack(Exception):
    """The request failed after the move went through."""


@tree_layout_only
class RelocationTests(IsolatedMediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.docs = tree.create_folder(self.user, "Docs")
        tree.create_folder(self.user, "Empty", parent=self.docs)
        self.file = tree.create_file(
            self.user, "a.txt", parent=self.docs, content=ContentFile(b"bytes")
        )

    def settle(self):
        later = timezone.now() + timedelta(seconds=5)
        return relocations.settle_stale(older_than=timedelta(0), now=later)

    def rename_then_roll_back(self):
        with self.assertRaises(_RolledBack), transaction.atomic():
            tree.rename(self.docs, "Archive")
            raise _RolledBack

    def blobs(self):
        return sorted(blob.name for blob in default_storage.iter_blobs("files"))

    def assert_tree_mirrors_rows(self):
        self.file.refresh_from_db()
        self.assertEqual(self.blobs(), [self.file.content.name])
        with self.file.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"bytes")

    def test_a_move_is_journaled_until_its_transaction_commits(self):
        tree.rename(self.docs, "Archive")

        (entry,) = relocations.entries()
        self.assertEqual(entry.source, "files/users/alice/Docs")
        self.assertEqual(entry.destination, "files/users/alice/Archive")

    def test_a_committed_move_ends_its_entry(self):
        with self.captureOnCommitCallbacks(execute=True):
            tree.rename(self.docs, "Archive")

        self.assertEqual(relocations.entries(), [])
        self.assert_tree_mirrors_rows()

    def test_a_move_that_fails_ends_its_entry(self):
        backend = type(default_storage.backend)
        with (
            mock.patch.object(backend, "relocate", side_effect=OSError("refused")),
            self.assertRaises(OSError),
        ):
            tree.rename(self.docs, "Archive")

        self.assertEqual(relocations.entries(), [])

    def test_settling_drops_what_a_crash_after_the_commit_left(self):
        """The rows moved, the worker died before dropping the sources."""
        tree.rename(self.docs, "Archive")  # the commit hook never runs

        settled = self.settle()

        self.assertEqual(settled.entries, 1)
        self.assertEqual(relocations.entries(), [])
        self.assert_tree_mirrors_rows()
        self.assertEqual(self.file.content.name, "files/users/alice/Archive/a.txt")
        self.assertFalse(default_storage.is_dir("files/users/alice/Docs"))

    def test_settling_undoes_a_move_its_transaction_rolled_back(self):
        self.rename_then_roll_back()

        self.settle()

        self.assertEqual(relocations.entries(), [])
        self.assert_tree_mirrors_rows()
        self.assertEqual(self.file.content.name, "files/users/alice/Docs/a.txt")
        self.assertFalse(default_storage.is_dir("files/users/alice/Archive"))

    def test_settling_a_rolled_back_move_keeps_its_empty_folders(self):
        self.rename_then_roll_back()

        self.settle()

        self.assertTrue(default_storage.is_dir("files/users/alice/Docs/Empty"))

    def test_a_young_entry_is_left_to_its_move(self):
        tree.rename(self.docs, "Archive")

        settled = relocations.settle_stale()

        self.assertEqual(settled.entries, 0)
        self.assertEqual(len(relocations.entries()), 1)

    def test_bytes_no_file_points_at_are_kept(self):
        storage = default_storage
        storage.save("files/users/alice/stray.txt", ContentFile(b"stray"))
        relocations.begin("files/users/alice/stray.txt", "files/users/alice/gone.txt")

        settled = self.settle()

        self.assertEqual(settled.undecided, ["files/users/alice/stray.txt"])
        self.assertTrue(storage.exists("files/users/alice/stray.txt"))

    def test_the_sync_adopts_nothing_a_move_left_unsettled(self):
        """Before settling: neither a copy nor a source comes back as a file,
        and the file whose bytes sit on the other side is not trashed."""
        self.rename_then_roll_back()
        before = set(File.objects.values_list("pk", "deleted_at"))

        disk_sync.sync_user_tree(self.user)

        self.assertEqual(set(File.objects.values_list("pk", "deleted_at")), before)

    def test_the_sync_adopts_nothing_a_crash_after_the_commit_left(self):
        tree.rename(self.docs, "Archive")
        before = set(File.objects.values_list("pk", "deleted_at"))

        disk_sync.sync_user_tree(self.user)

        self.assertEqual(set(File.objects.values_list("pk", "deleted_at")), before)

    def test_the_daily_task_settles_entries_older_than_a_day(self):
        tree.rename(self.docs, "Archive")
        two_days_on = timezone.now() + timedelta(days=2)

        with mock.patch(
            "workspace.files.services.relocations.timezone.now",
            return_value=two_days_on,
        ):
            result = files_tasks.settle_relocations.run()

        self.assertEqual(result["settled"], 1)
        self.assertEqual(relocations.entries(), [])
        self.assert_tree_mirrors_rows()


class RelocationOnObjectStorageTests(ObjectStorageTestCase):
    def settle(self):
        later = timezone.now() + timedelta(seconds=5)
        return relocations.settle_stale(older_than=timedelta(0), now=later)

    def test_a_rename_journals_nothing(self):
        docs = tree.create_folder(self.user, "Docs")
        self.upload("a.txt", b"bytes", parent=docs)

        tree.rename(docs, "Archive")

        self.assertEqual(relocations.entries(), [])

    def test_settling_drops_the_source_a_move_left_under_the_tree_layout(self):
        """The rows moved, the worker died before dropping the source."""
        archive = tree.create_folder(self.user, "Archive")
        f = self.written_under_the_tree_layout("a.txt", b"bytes", parent=archive)
        self.s3.put_object(
            Bucket=self.bucket, Key="files/users/alice/Docs/a.txt", Body=b"bytes"
        )
        relocations.begin("files/users/alice/Docs", "files/users/alice/Archive")

        settled = self.settle()

        self.assertEqual(settled.dropped, ["files/users/alice/Docs/a.txt"])
        self.assertEqual(relocations.entries(), [])
        self.assertEqual(self.keys(), ["files/users/alice/Archive/a.txt"])
        self.assertEqual(self.read(f), b"bytes")

    def test_settling_keeps_bytes_no_file_names(self):
        stray = "files/users/alice/stray.txt"
        self.s3.put_object(Bucket=self.bucket, Key=stray, Body=b"stray")
        relocations.begin(stray, "files/users/alice/gone.txt")

        settled = self.settle()

        self.assertEqual(settled.undecided, [stray])
        self.assertEqual(self.keys(), [stray])

    def test_settling_drops_them_for_a_move_of_blobs_only_a_row_can_claim(self):
        """A blob re-keyed, then left by its file before the move settled."""
        original = "files/users/alice/old.txt"
        self.s3.put_object(Bucket=self.bucket, Key=original, Body=b"old")
        relocations.begin(
            original, "blobs/01999999-0000-7000-8000-000000000000", discard_unnamed=True
        )

        settled = self.settle()

        self.assertEqual(settled.dropped, [original])
        self.assertEqual(settled.undecided, [])
        self.assertEqual(self.keys(), [])

    def test_such_a_move_still_keeps_the_side_a_file_names(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.written_under_the_tree_layout("a.txt", b"bytes", parent=docs)
        copy = "blobs/01999999-0000-7000-8000-000000000000"
        self.s3.put_object(Bucket=self.bucket, Key=copy, Body=b"bytes")
        relocations.begin("files/users/alice/Docs/a.txt", copy, discard_unnamed=True)

        settled = self.settle()

        self.assertEqual(settled.dropped, [copy])
        self.assertEqual(self.keys(), ["files/users/alice/Docs/a.txt"])
        self.assertEqual(self.read(f), b"bytes")

    def test_settling_drops_the_copy_of_a_move_that_rolled_back(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.written_under_the_tree_layout("a.txt", b"bytes", parent=docs)
        self.s3.put_object(
            Bucket=self.bucket, Key="files/users/alice/Archive/a.txt", Body=b"bytes"
        )
        relocations.begin("files/users/alice/Docs", "files/users/alice/Archive")

        settled = self.settle()

        self.assertEqual(settled.dropped, ["files/users/alice/Archive/a.txt"])
        self.assertEqual(self.keys(), ["files/users/alice/Docs/a.txt"])
        self.assertEqual(self.read(f), b"bytes")


class ReferencedNamesTests(TestCase):
    def test_among_more_names_than_one_statement_binds(self):
        parameter_limit = 40
        user = get_user_model().objects.create_user(username="keeper", password="x")
        kept = tree.create_file(
            user, "kept.txt", content=ContentFile(b"bytes", name="kept.txt")
        )
        names = [
            f"files/users/keeper/ghost-{i}.txt" for i in range(parameter_limit * 2)
        ]
        names.append(kept.content.name)

        with sqlite_parameter_limit(parameter_limit):
            referenced = relocations._referenced(names)

        self.assertEqual(referenced, {kept.content.name})
