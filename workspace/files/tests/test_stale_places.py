"""Tree operations handed a node loaded before a folder above it was renamed.

The caller's copy names a path and a blob the rename has left. What two
connections do to each other at the same time is in ``test_cleanup_races``.
"""

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import disk_sync, transfers, trash, tree
from workspace.files.tests.layouts import tree_layout_only

User = get_user_model()


@tree_layout_only
class StalePlaceTests(IsolatedMediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="stale", password="pw")
        self.folder = tree.create_folder(self.user, "Photos")
        self.node = self._file("a.txt", self.folder)

    def _file(self, name, parent=None, data=b"data"):
        return tree.create_file(self.user, name, parent, content=ContentFile(data))

    def _rename_folder(self):
        with self.captureOnCommitCallbacks(execute=True):
            tree.rename(File.objects.get(pk=self.folder.pk), "Photos 2025")

    def _assert_settled_at(self, node, path, data=b"data"):
        """The row, the bytes and the disk agree, and a sync changes nothing."""
        self.assertEqual(disk_sync.sync_user_tree(self.user), disk_sync.SyncResult())
        node = File.objects.get(pk=node.pk)
        self.assertEqual((node.path, node.deleted_at), (path, None))
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), data)

    def test_a_file_is_renamed_where_its_folder_is_now(self):
        stale = File.objects.get(pk=self.node.pk)
        self._rename_folder()
        with self.captureOnCommitCallbacks(execute=True):
            tree.rename(stale, "b.txt")
        self._assert_settled_at(self.node, "Photos 2025/b.txt")

    def test_a_rename_of_a_file_moved_meanwhile_leaves_it_in_its_new_folder(self):
        stale = File.objects.get(pk=self.node.pk)
        other = tree.create_folder(self.user, "Other")
        with self.captureOnCommitCallbacks(execute=True):
            tree.move(File.objects.get(pk=self.node.pk), other)
            tree.rename(stale, "b.txt")
        self._assert_settled_at(self.node, "Other/b.txt")

    def test_a_file_is_moved_out_of_a_folder_renamed_meanwhile(self):
        stale = File.objects.get(pk=self.node.pk)
        self._rename_folder()
        with self.captureOnCommitCallbacks(execute=True):
            tree.move(stale, None)
        self._assert_settled_at(self.node, "a.txt")

    def test_a_file_is_trashed_from_a_folder_renamed_meanwhile(self):
        stale = File.objects.get(pk=self.node.pk)
        self._rename_folder()
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(stale)
        with File.objects.get(pk=self.node.pk).content.open("rb") as handle:
            self.assertEqual(handle.read(), b"data")
        with self.captureOnCommitCallbacks(execute=True):
            trash.restore(File.objects.get(pk=self.node.pk))
        self._assert_settled_at(self.node, "Photos 2025/a.txt")

    def test_a_file_is_restored_into_a_folder_renamed_meanwhile(self):
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(self.node)
        stale = File.objects.get(pk=self.node.pk)
        self._rename_folder()
        with self.captureOnCommitCallbacks(execute=True):
            trash.restore(stale)
        self._assert_settled_at(self.node, "Photos 2025/a.txt")

    def test_a_folder_restored_twice_leaves_what_was_trashed_apart(self):
        apart = self._file("apart.txt", self.folder)
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(apart)
            trash.soft_delete(self.folder)
        stale = File.objects.get(pk=self.folder.pk)
        with self.captureOnCommitCallbacks(execute=True):
            trash.restore(File.objects.get(pk=self.folder.pk))
            trash.restore(stale)
        apart.refresh_from_db()
        self.assertIsNotNone(apart.deleted_at)

    def test_a_file_replaces_one_whose_folder_was_renamed_meanwhile(self):
        moved = self._file("a.txt", data=b"newer")
        stale = File.objects.get(pk=self.node.pk)
        self._rename_folder()
        with self.captureOnCommitCallbacks(execute=True):
            transfers.move_onto(self.user, moved, stale)
        self._assert_settled_at(self.node, "Photos 2025/a.txt", b"newer")

    def test_a_folder_is_not_moved_into_one_it_came_to_hold(self):
        target = tree.create_folder(self.user, "Target")
        folder = File.objects.get(pk=self.folder.pk)
        with self.captureOnCommitCallbacks(execute=True):
            tree.move(File.objects.get(pk=target.pk), folder)
        with self.assertRaises(ValueError):
            tree.move(folder, target)
