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
from workspace.files.services import disk_sync, trash, tree
from workspace.files.services.extract import _take_back
from workspace.files.services.hard_delete import hard_delete_in_batches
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
    def test_a_folder_renamed_while_its_old_place_is_taken_keeps_its_content(self):
        user = User.objects.create_user(username="renamed", password="pw")
        folder = tree.create_folder(user, "Work")
        content = ContentFile(b"draft", name="draft.txt")
        node = tree.create_file(user, "draft.txt", folder, content=content)
        renamed = threading.Event()
        threads, outcome = [], {}

        def rename():
            with transaction.atomic():
                tree.rename(File.objects.get(pk=folder.pk), "Work 2025")
                default_storage.make_dir(f"files/users/{user.username}/Work")
                renamed.set()
                outcome["sync_waited"] = another_connection_waits_on_a_lock()

        scan = disk_sync._Walk.scan

        # The walk finds the directory made again at the folder's old place,
        # with rows that do not say it moved until the rename commits.
        def scan_once_renamed(walk, storage_prefix):
            if storage_prefix.endswith("/Work") and not threads:
                threads.append(in_thread(rename))
                self.assertTrue(renamed.wait(5))
            return scan(walk, storage_prefix)

        with mock.patch.object(disk_sync._Walk, "scan", scan_once_renamed):
            result = disk_sync.sync_user_tree(user)
        threads[0].join()

        self.assertEqual(outcome, {"sync_waited": True})
        self.assertEqual(result, disk_sync.SyncResult())
        node.refresh_from_db()
        self.assertEqual((node.deleted_at, node.path), (None, "Work 2025/draft.txt"))
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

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

    def test_a_rename_committed_while_the_sync_holds_its_folder_is_carried_along(self):
        user = User.objects.create_user(username="renamer", password="pw")
        folder = tree.create_folder(user, "Archive")
        default_storage.replace(
            f"files/users/{user.username}/Archive/dropped.txt",
            ContentFile(b"draft"),
        )
        lock_folder = tree._lock_folder
        threads, outcome = [], {}

        def rename():
            tree.rename(File.objects.get(pk=folder.pk), "Archive 2")
            outcome["renamed"] = True

        # The sync holds the folder's lock while the rename waits on it: the
        # row it registers is then carried along by the rename's path and
        # content rewrite, instead of being left at the folder's old place.
        def lock_then_hold(pk):
            row = lock_folder(pk)
            threads.append(in_thread(rename))
            outcome["sync_waited"] = another_connection_waits_on_a_lock()
            return row

        with mock.patch.object(tree, "_lock_folder", lock_then_hold):
            result = disk_sync.sync_user_tree(user)
        threads[0].join()

        self.assertEqual(outcome, {"sync_waited": True, "renamed": True})
        self.assertEqual(result, disk_sync.SyncResult(files_created=1))
        node = File.objects.get(owner=user, name="dropped.txt")
        self.assertEqual(node.path, "Archive 2/dropped.txt")
        self.assertEqual(
            node.content.name,
            f"files/users/{user.username}/Archive 2/dropped.txt",
        )
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

    def test_a_rename_of_a_folder_above_committed_while_the_sync_holds_its_chain_is_carried_along(
        self,
    ):
        user = User.objects.create_user(username="above", password="pw")
        top = tree.create_folder(user, "Top")
        tree.create_folder(user, "Inner", top)
        default_storage.replace(
            f"files/users/{user.username}/Top/Inner/dropped.txt",
            ContentFile(b"draft"),
        )
        lock_folder = tree._lock_folder
        threads, outcome = [], {}

        def rename():
            tree.rename(File.objects.get(pk=top.pk), "Top 2")
            outcome["renamed"] = True

        # Locking the folder alone would not do: the rename of the folder
        # above would rewrite the paths below it against a snapshot without
        # the registered row. The whole chain is held, topmost first.
        def lock_then_hold(pk):
            row = lock_folder(pk)
            threads.append(in_thread(rename))
            outcome["sync_waited"] = another_connection_waits_on_a_lock()
            return row

        with mock.patch.object(tree, "_lock_folder", lock_then_hold):
            result = disk_sync.sync_user_tree(user)
        threads[0].join()

        self.assertEqual(outcome, {"sync_waited": True, "renamed": True})
        self.assertEqual(result, disk_sync.SyncResult(files_created=1))
        node = File.objects.get(owner=user, name="dropped.txt")
        self.assertEqual(node.path, "Top 2/Inner/dropped.txt")
        self.assertEqual(
            node.content.name,
            f"files/users/{user.username}/Top 2/Inner/dropped.txt",
        )
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

    def test_a_folder_trashed_while_the_sync_holds_it_takes_the_new_file_along(self):
        user = User.objects.create_user(username="trasher", password="pw")
        top = tree.create_folder(user, "Top")
        tree.create_folder(user, "Inner", top)
        default_storage.replace(
            f"files/users/{user.username}/Top/Inner/dropped.txt",
            ContentFile(b"draft"),
        )
        lock_folder = tree._lock_folder
        threads, outcome = [], {}

        def trash_top():
            trash.soft_delete(File.objects.get(pk=top.pk), acting_user=user)

        def lock_then_hold(pk):
            row = lock_folder(pk)
            threads.append(in_thread(trash_top))
            outcome["trash_waited"] = another_connection_waits_on_a_lock()
            return row

        with mock.patch.object(tree, "_lock_folder", lock_then_hold):
            result = disk_sync.sync_user_tree(user)
        threads[0].join()

        self.assertEqual(outcome, {"trash_waited": True})
        self.assertEqual(result, disk_sync.SyncResult(files_created=1))
        node = File.objects.get(owner=user, name="dropped.txt")
        top.refresh_from_db()
        self.assertIsNotNone(top.deleted_at)
        self.assertEqual(node.deleted_at, top.deleted_at)
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

    def test_a_folder_being_renamed_is_left_to_the_next_sync(self):
        user = User.objects.create_user(username="crosser", password="pw")
        top = tree.create_folder(user, "Top")
        inner = tree.create_folder(user, "Inner", top)
        default_storage.replace(
            f"files/users/{user.username}/Top/Inner/dropped.txt",
            ContentFile(b"draft"),
        )
        renaming, synced = threading.Event(), threading.Event()
        touch_folders = tree.touch_folders
        threads = []

        # The rename holds Inner and is about to date Top: a sync that held
        # Top while it waited for Inner would deadlock with it.
        def touch_once_synced(*folder_ids):
            renaming.set()
            synced.wait(5)
            touch_folders(*folder_ids)

        def rename():
            tree.rename(File.objects.get(pk=inner.pk), "Inner 2")

        hash_file = tree.hash_storage_file

        def hash_then_rename(storage, name):
            digest = hash_file(storage, name)
            threads.append(in_thread(rename))
            self.assertTrue(renaming.wait(5))
            return digest

        with (
            mock.patch.object(tree, "touch_folders", touch_once_synced),
            mock.patch.object(tree, "hash_storage_file", hash_then_rename),
        ):
            result = disk_sync.sync_user_tree(user)
            synced.set()
            threads[0].join()

        self.assertEqual(result, disk_sync.SyncResult())
        self.assertFalse(File.objects.filter(name="dropped.txt").exists())
        self.assertEqual(
            disk_sync.sync_user_tree(user), disk_sync.SyncResult(files_created=1)
        )
        node = File.objects.get(owner=user, name="dropped.txt")
        self.assertEqual(node.path, "Top/Inner 2/dropped.txt")
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")

    def test_a_folder_that_changed_parents_as_its_chain_is_locked_can_be_read(self):
        user = User.objects.create_user(username="swapper", password="pw")
        first = tree.create_folder(user, "A")
        second = tree.create_folder(user, "B")
        inner = tree.create_folder(user, "Inner", first)
        default_storage.replace(
            f"files/users/{user.username}/A/Inner/dropped.txt",
            ContentFile(b"draft"),
        )
        folder_chain, lock_folder = tree._folder_chain, tree._lock_folder
        threads = []

        # Inner ends up at the path it had, below another folder than the one
        # the walk up found.
        def swap():
            tree.move(File.objects.get(pk=inner.pk), second, acting_user=user)
            tree.rename(File.objects.get(pk=first.pk), "Old")
            tree.rename(File.objects.get(pk=second.pk), "A")

        def chain_then_swap(pk):
            chain = folder_chain(pk)
            in_thread(swap).join()
            return chain

        def rename():
            tree.rename(File.objects.get(pk=second.pk), "C")

        def lock_then_hold(pk):
            row = lock_folder(pk)
            threads.append(in_thread(rename))
            another_connection_waits_on_a_lock(timeout=2)
            return row

        with (
            mock.patch.object(tree, "_folder_chain", chain_then_swap),
            mock.patch.object(tree, "_lock_folder", lock_then_hold),
        ):
            disk_sync.sync_user_tree(user)
        threads[0].join()
        disk_sync.sync_user_tree(user)

        node = File.objects.get(owner=user, name="dropped.txt")
        self.assertEqual((node.path, node.parent_id), ("C/Inner/dropped.txt", inner.pk))
        with node.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"draft")
