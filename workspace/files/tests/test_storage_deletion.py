"""Hard-deleting a File row must remove its data on disk.

Regression: the pre_delete signal rebuilt folder paths by hand using the
pre-migration-0022 layout (``files/<username>/...`` instead of
``files/users/<username>/...``), so purged folders survived on disk and were
resurrected in the DB by the next filesystem sync.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase

from workspace.files.models import File
from workspace.files.services import disk_sync, trash, tree
from workspace.files.services.hard_delete import hard_delete_tree
from workspace.files.tests.layouts import tree_layout_only

User = get_user_model()


class HardDeleteStorageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="deluser",
            email="del@test.com",
            password="pass",
        )

    def _user_root(self):
        return f"files/users/{self.user.username}"

    def _purge(self, node):
        # Object storage drops what trashing copied once the transaction commits.
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(node, acting_user=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            hard_delete_tree(node)

    def test_hard_delete_file_removes_blob(self):
        f = tree.create_file(
            self.user,
            "doc.txt",
            content=ContentFile(b"bytes", name="doc.txt"),
        )
        blob = f.content.name
        self.assertTrue(default_storage.is_file(blob))

        self._purge(f)

        self.assertFalse(default_storage.exists(blob))

    @tree_layout_only
    def test_purge_trashed_folder_removes_directory(self):
        folder = tree.create_folder(self.user, "Docs")
        folder_dir = f"{self._user_root()}/Docs"
        self.assertTrue(default_storage.is_dir(folder_dir))

        self._purge(folder)

        self.assertFalse(default_storage.exists(folder_dir))

    @tree_layout_only
    def test_purge_nested_trashed_folder_removes_directory(self):
        # The old signal stripped the first segment of ``path``, so a nested
        # folder pointed at the wrong directory even relative to its base.
        parent = tree.create_folder(self.user, "Docs")
        sub = tree.create_folder(self.user, "Sub", parent)
        sub_dir = f"{self._user_root()}/Docs/Sub"
        self.assertTrue(default_storage.is_dir(sub_dir))

        self._purge(sub)

        self.assertFalse(default_storage.exists(sub_dir))
        self.assertTrue(default_storage.is_dir(f"{self._user_root()}/Docs"))

    @tree_layout_only
    def test_purge_group_folder_removes_directory(self):
        group = Group.objects.create(name="Team")
        folder = tree.create_folder(self.user, "Team", group=group)
        group_dir = "files/groups/Team"
        self.assertTrue(default_storage.is_dir(group_dir))

        # A group root only reaches the trash with its group, through the
        # model method the group's pre_delete hook calls. Object storage drops
        # what trashing copied once the transaction commits.
        with self.captureOnCommitCallbacks(execute=True):
            trash.trash_subtree(folder)
        with self.captureOnCommitCallbacks(execute=True):
            hard_delete_tree(folder)

        self.assertFalse(default_storage.exists(group_dir))

    def test_dot_names_are_rejected_at_save(self):
        for name in (".", ".."):
            with self.assertRaises(ValueError):
                tree.create_folder(self.user, name)

    @tree_layout_only
    def test_purge_refuses_dot_dot_path_components(self):
        # A row named '.' or '..' (legacy data, hand-edited DB) resolves to an
        # ancestor directory; the cleanup must fail closed instead of running
        # rmtree there and taking unrelated data with it.
        keep = tree.create_folder(self.user, "Keep")
        keep_dir = f"{self._user_root()}/Keep"

        for evil_name in (".", ".."):
            folder = tree.create_folder(self.user, "Evil")
            # Bypass File.save() validation, as corrupt data would.
            File.objects.filter(pk=folder.pk).update(name=evil_name, path=evil_name)
            folder.refresh_from_db()

            hard_delete_tree(folder)

            self.assertTrue(default_storage.is_dir(keep_dir))
            self.assertTrue(default_storage.is_dir(self._user_root()))
        self.assertTrue(File.objects.filter(pk=keep.pk).exists())

    def test_purged_folder_does_not_reappear_after_sync(self):
        # The user-visible symptom: purge the folder, hit refresh, it's back.
        folder = tree.create_folder(self.user, "Ghost")
        self._purge(folder)

        disk_sync.sync_user_tree(self.user)

        self.assertFalse(File.objects.filter(owner=self.user, name="Ghost").exists())
