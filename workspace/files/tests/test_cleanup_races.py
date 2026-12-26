"""Cleanups that delete in several statements, raced by another connection.

The racing transaction commits once the cleanup is seen waiting on its lock.
PostgreSQL only: in production SQLite serializes writers with BEGIN IMMEDIATE
and busy_timeout, but the test database is a shared-cache in-memory one, whose
table locks refuse a second connection instead of making it wait.
"""

import threading
import time
from datetime import timedelta
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import Collector
from django.test import TransactionTestCase
from django.utils import timezone

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.common.tests.races import another_connection_waits_on_a_lock, in_thread
from workspace.files.models import File
from workspace.files.services import disk_sync, transfers, trash, tree
from workspace.files.services.extract import _take_back
from workspace.files.services.hard_delete import hard_delete_in_batches
from workspace.files.services.tree_locks import lock_in_tree
from workspace.files.tests.layouts import tree_layout_only

User = get_user_model()

ON_POSTGRES = skipUnless(
    connection.vendor == "postgresql", "row locks and snapshots of PostgreSQL"
)


@ON_POSTGRES
class PurgeRaceTests(TransactionTestCase):
    def test_a_restore_committed_while_the_purge_waits_for_its_lock_is_kept(self):
        user = User.objects.create_user(username="restorer", password="pw")
        node = tree.create_file(user, "kept.txt")
        trash.soft_delete(node, acting_user=user)
        cutoff = timezone.now() - timedelta(days=30)
        File.objects.filter(pk=node.pk).update(deleted_at=cutoff - timedelta(days=15))
        restored, purging = threading.Event(), threading.Event()
        outcome = {}

        # The restore is written but not committed while the purge reads its
        # keys, and commits once the purge waits on what the restore holds.
        def restore():
            with transaction.atomic():
                trash.restore(File.objects.get(pk=node.pk), acting_user=user)
                restored.set()
                purging.wait(5)
                outcome["purge_waited"] = another_connection_waits_on_a_lock()

        thread = in_thread(restore)
        self.assertTrue(restored.wait(5))
        purging.set()
        hard_delete_in_batches(File.objects.filter(deleted_at__lte=cutoff))
        thread.join()

        self.assertEqual(outcome, {"purge_waited": True})
        node = File.objects.get(pk=node.pk)
        self.assertIsNone(node.deleted_at)


@ON_POSTGRES
class ExtractionTakeBackRaceTests(TransactionTestCase):
    def test_a_file_added_while_a_created_folder_is_taken_back_is_never_lost(self):
        user = User.objects.create_user(username="extractor", password="pw")
        created = tree.create_folder(user, "new")
        inserted, go, settled = threading.Event(), threading.Event(), threading.Event()
        outcome = {}

        def member_adds_a_file():
            try:
                with transaction.atomic():
                    File.objects.create(
                        owner=user,
                        name="theirs.txt",
                        parent_id=created.pk,
                        node_type=File.NodeType.FILE,
                    )
                    inserted.set()
                    go.wait(5)
                outcome["committed"] = True
            except IntegrityError:
                outcome["refused"] = True
            finally:
                settled.set()

        original = Collector.related_objects
        paused = []

        # The member commits once the folder is chosen for deletion and
        # before the cascade looks for its children - or waits on its lock.
        def commit_between(self, *args, **kwargs):
            if not paused:
                paused.append(True)
                go.set()
                deadline = time.monotonic() + 10
                while not settled.wait(0.02) and time.monotonic() < deadline:
                    if another_connection_waits_on_a_lock(timeout=0):
                        outcome["member_waited"] = True
                        break
            return original(self, *args, **kwargs)

        thread = in_thread(member_adds_a_file)
        self.assertTrue(inserted.wait(5))
        with mock.patch.object(Collector, "related_objects", commit_between):
            _take_back([created.pk], user)
        thread.join()

        theirs = File.objects.filter(name="theirs.txt")
        if outcome.get("committed"):
            self.assertTrue(theirs.exists())
        else:
            self.assertEqual(outcome, {"member_waited": True, "refused": True})
            self.assertFalse(theirs.exists())


@ON_POSTGRES
@tree_layout_only
class DiskSyncRaceTests(IsolatedMediaRootMixin, TransactionTestCase):
    def test_a_move_committed_while_the_sync_waits_for_its_row_is_kept(self):
        user = User.objects.create_user(username="mover", password="pw")
        folder = tree.create_folder(user, "Archive")
        node = tree.create_file(user, "draft.txt", content=ContentFile(b"draft"))
        moved = threading.Event()
        threads, outcome = [], {}

        def move():
            with transaction.atomic():
                tree.move(File.objects.get(pk=node.pk), folder, acting_user=user)
                moved.set()
                outcome["sync_waited"] = another_connection_waits_on_a_lock()

        scan = disk_sync._Walk.scan

        # The bytes leave the root before the sync reads it, once it no longer
        # looks at the journal of moves, and the rows are committed when it
        # waits for the one it misses there.
        def scan_once_moved(walk, storage_prefix):
            if not threads:
                threads.append(in_thread(move))
                self.assertTrue(moved.wait(5))
            return scan(walk, storage_prefix)

        with mock.patch.object(disk_sync._Walk, "scan", scan_once_moved):
            result = disk_sync.sync_user_tree(user)
        threads[0].join()

        self.assertEqual(outcome, {"sync_waited": True})
        self.assertEqual(result, disk_sync.SyncResult())
        node.refresh_from_db()
        self.assertEqual((node.deleted_at, node.parent_id), (None, folder.pk))
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

    def _race_a_rename(self, folder, write):
        """Run *write* while the rename of *folder* has yet to commit, then
        sync the disk: whatever was written has to have followed the rename."""
        user = folder.owner
        renamed, outcome = threading.Event(), {}

        def rename_folder():
            with transaction.atomic():
                tree.rename(File.objects.get(pk=folder.pk), "Photos 2025")
                renamed.set()
                outcome["write_waited"] = another_connection_waits_on_a_lock()

        thread = in_thread(rename_folder)
        self.assertTrue(renamed.wait(5))
        node = write()
        thread.join()

        self.assertEqual(outcome, {"write_waited": True})
        self.assertEqual(disk_sync.sync_user_tree(user), disk_sync.SyncResult())
        node.refresh_from_db()
        self.assertIsNone(node.deleted_at)
        if node.node_type == File.NodeType.FILE:
            with node.content.open("rb") as handle:
                self.assertEqual(handle.read(), b"new")
        return node

    def _photos(self):
        user = User.objects.create_user(username="renamer", password="pw")
        return user, tree.create_folder(user, "Photos")

    def test_a_file_uploaded_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        node = self._race_a_rename(
            folder,
            lambda: tree.create_file(
                user, "new.txt", folder, content=ContentFile(b"new")
            ),
        )
        self.assertEqual(node.path, "Photos 2025/new.txt")

    def test_a_file_uploaded_while_a_folder_higher_up_is_renamed_goes_along(self):
        user, folder = self._photos()
        inner = tree.create_folder(user, "Inner", folder)
        node = self._race_a_rename(
            folder,
            lambda: tree.create_file(
                user, "new.txt", inner, content=ContentFile(b"new")
            ),
        )
        self.assertEqual(node.path, "Photos 2025/Inner/new.txt")

    def test_a_folder_created_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        node = self._race_a_rename(
            folder, lambda: tree.create_folder(user, "Inner", folder)
        )
        self.assertEqual(node.path, "Photos 2025/Inner")

    def test_a_file_copied_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        source = tree.create_file(user, "new.txt", content=ContentFile(b"new"))
        node = self._race_a_rename(folder, lambda: tree.copy(source, folder, user))
        self.assertEqual(node.path, "Photos 2025/new.txt")

    def test_a_file_moved_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        source = tree.create_file(user, "new.txt", content=ContentFile(b"new"))

        def move():
            tree.move(source, folder)
            return source

        node = self._race_a_rename(folder, move)
        self.assertEqual(node.path, "Photos 2025/new.txt")

    def test_a_file_renamed_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        source = tree.create_file(user, "old.txt", folder, content=ContentFile(b"new"))
        node = self._race_a_rename(folder, lambda: tree.rename(source, "new.txt"))
        self.assertEqual(node.path, "Photos 2025/new.txt")

    def test_a_file_restored_while_its_folder_is_renamed_goes_along(self):
        user, folder = self._photos()
        source = tree.create_file(user, "new.txt", folder, content=ContentFile(b"new"))
        trash.soft_delete(source)

        def restore():
            trash.restore(source)
            return source

        node = self._race_a_rename(folder, restore)
        self.assertEqual(node.path, "Photos 2025/new.txt")


@ON_POSTGRES
class TreeLockTests(IsolatedMediaRootMixin, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="locker", password="pw")

    def _race(self, first, second):
        """Run *second* once *first* is done but not committed."""
        done, outcome = threading.Event(), {}

        def run_first():
            with transaction.atomic():
                first()
                done.set()
                outcome["second_waited"] = another_connection_waits_on_a_lock()

        thread = in_thread(run_first)
        self.assertTrue(done.wait(5))
        try:
            second()
        finally:
            thread.join()
        self.assertEqual(outcome, {"second_waited": True})

    def test_two_folders_are_not_moved_into_each_other(self):
        left = tree.create_folder(self.user, "Left")
        right = tree.create_folder(self.user, "Right")

        def move_right():
            with self.assertRaises(ValueError):
                tree.move(right, left)

        self._race(
            lambda: tree.move(
                File.objects.get(pk=left.pk), File.objects.get(pk=right.pk)
            ),
            move_right,
        )
        right.refresh_from_db()
        self.assertIsNone(right.parent_id)

    def test_a_lock_follows_a_folder_moved_while_it_waited(self):
        above = tree.create_folder(self.user, "Above")
        folder = tree.create_folder(self.user, "Folder")
        node = tree.create_file(self.user, "a.txt", folder)
        renaming = {}

        def lock():
            with transaction.atomic():
                lock_in_tree(node.pk)
                # The folder above is one the walk did not know of.
                thread = in_thread(lambda: tree.rename(above, "Renamed"))
                renaming["waits"] = another_connection_waits_on_a_lock()
            thread.join()

        self._race(lambda: tree.move(File.objects.get(pk=folder.pk), above), lock)
        self.assertEqual(renaming, {"waits": True})
        node.refresh_from_db()
        self.assertEqual(node.path, "Renamed/Folder/a.txt")

    def _against_a_rename_holding_the_folder(self, act, *, trashed=False):
        """Run *act* on a file while a rename of it holds its folder and has
        yet to lock the file: taking the file first would be a deadlock."""
        folder = tree.create_folder(self.user, "Folder")
        node = tree.create_file(self.user, "a.txt", folder, content=ContentFile(b"a"))
        if trashed:
            trash.soft_delete(node)
        held, outcome = threading.Event(), {}

        def rename():
            with transaction.atomic():
                lock_in_tree(folder.pk)
                held.set()
                outcome["act_waited"] = another_connection_waits_on_a_lock()
                tree.rename(File.objects.get(pk=node.pk), "b.txt")

        thread = in_thread(rename)
        self.assertTrue(held.wait(5))
        try:
            act(node)
        finally:
            thread.join()
        self.assertEqual(outcome, {"act_waited": True})

    def test_a_trashed_file_takes_its_folder_first(self):
        self._against_a_rename_holding_the_folder(trash.soft_delete)

    def test_a_restored_file_takes_its_folder_first(self):
        self._against_a_rename_holding_the_folder(trash.restore, trashed=True)

    def test_a_moved_file_takes_its_folder_first(self):
        self._against_a_rename_holding_the_folder(lambda node: tree.move(node, None))

    def test_a_file_moved_onto_another_takes_its_folder_first(self):
        target = tree.create_file(self.user, "t.txt", content=ContentFile(b"t"))
        self._against_a_rename_holding_the_folder(
            lambda node: transfers.move_onto(self.user, node, target)
        )

    @tree_layout_only
    def test_a_file_the_sync_trashes_takes_its_folder_first(self):
        def sync(node):
            default_storage.delete(node.content.name)
            disk_sync.sync_user_tree(self.user)

        self._against_a_rename_holding_the_folder(sync)
