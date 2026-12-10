"""Tests for the disk <-> DB synchronization."""

from django.contrib.auth import get_user_model
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import disk_sync, tree
from workspace.files.tests.layouts import tree_layout_only

User = get_user_model()


@tree_layout_only
class DiskSyncStoragePrefixTests(TestCase):
    """Verify the sync service uses the canonical ``files/users/<username>/`` prefix.

    The personal-files storage layout is owned by ``File.upload_to`` (see
    ``workspace/files/models.py``) and was normalized by migration 0022. Sync
    must read from and register paths under the same root, otherwise it would
    treat every existing file as missing on disk and soft-delete the lot.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="syncuser",
            email="sync@test.com",
            password="pass",
        )

    def _write(self, *parts, contents=b"data"):
        name = "/".join(["files", "users", self.user.username, *parts])
        default_storage.replace(name, ContentFile(contents))
        return name

    def test_recursive_sync_registers_files_under_canonical_prefix(self):
        self._write("report.pdf", contents=b"%PDF-1.4 test")

        disk_sync.sync_user_tree(self.user)

        f = File.objects.get(owner=self.user, name="report.pdf")
        self.assertEqual(
            f.content.name,
            f"files/users/{self.user.username}/report.pdf",
        )

    def test_shallow_sync_at_root_registers_under_canonical_prefix(self):
        self._write("notes.txt", contents=b"hello")

        disk_sync.sync_folder_level(self.user)

        f = File.objects.get(owner=self.user, name="notes.txt")
        self.assertEqual(
            f.content.name,
            f"files/users/{self.user.username}/notes.txt",
        )

    def test_shallow_sync_inside_subfolder_registers_under_canonical_prefix(self):
        # Folder must exist in DB for shallow sync to scan its disk path.
        from workspace.files.services import tree

        sub = tree.create_folder(self.user, "Sub")

        self._write("Sub", "inside.md", contents=b"# hi")

        disk_sync.sync_folder_level(self.user, sub)

        f = File.objects.get(owner=self.user, name="inside.md")
        self.assertEqual(
            f.content.name,
            f"files/users/{self.user.username}/Sub/inside.md",
        )

    def test_recursive_sync_does_not_soft_delete_existing_db_records(self):
        # Regression: with the wrong prefix, sync looked at files/<user>/ which
        # is empty, so every DB record under files/users/<user>/ was treated as
        # missing-on-disk and soft-deleted in phase 2.
        from django.core.files.base import ContentFile

        from workspace.files.services import tree

        f = tree.create_file(
            self.user,
            "keep.txt",
            content=ContentFile(b"keep me", name="keep.txt"),
        )

        disk_sync.sync_user_tree(self.user)

        f.refresh_from_db()
        self.assertIsNone(f.deleted_at)


@tree_layout_only
class SyncUnsafeUsernameTests(IsolatedMediaRootMixin, TestCase):
    """A username that is not a plain path segment must not widen the walk.

    New accounts cannot be named ``..`` any more, but one named so before that
    rule still is, and its root, ``files/users/..``, is the parent of every
    other user's tree: a sync that followed it would register their files as
    the account's own.
    """

    def setUp(self):
        super().setUp()
        alice = User.objects.create_user(username="alice", password="pw")
        tree.create_file(alice, "secret.txt", content=ContentFile(b"alice's secret"))
        self.intruder = User.objects.create_user(username="intruder", password="pw")
        User.objects.filter(pk=self.intruder.pk).update(username="..")
        self.intruder.refresh_from_db()

    def test_the_recursive_sync_adopts_nothing(self):
        with self.assertRaises(SuspiciousFileOperation):
            disk_sync.sync_user_tree(self.intruder)

        self.assertFalse(File.objects.filter(owner=self.intruder).exists())

    def test_the_shallow_sync_adopts_nothing(self):
        with self.assertRaises(SuspiciousFileOperation):
            disk_sync.sync_folder_level(self.intruder)

        self.assertFalse(File.objects.filter(owner=self.intruder).exists())
