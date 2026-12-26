"""A file gone for good is announced: to who reached it, once for what it held,
and whoever or whatever deleted it."""

import io
import zipfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import transaction
from django.db.models.signals import post_save, pre_delete
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from workspace.core.sse_registry import read_user_events
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.models import File, FileShare
from workspace.files.services import hard_delete, trash, tree
from workspace.files.services.content_writes import move_content_from
from workspace.files.services.extract import extract_zip
from workspace.files.services.hard_delete import (
    delete_for_good,
    delete_for_good_in_batches,
    hard_delete_tree,
)
from workspace.files.services.shortcuts import create_shortcut
from workspace.files.sse_provider import SLUG
from workspace.files.tasks import purge_trash

User = get_user_model()

DELETED = "files.file.deleted"
TRASHED = "files.file.trashed"
RESTORED = "files.file.restored"


class DeletionAnnouncementTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user(username="alice", password="pw")
        self.friend = User.objects.create_user(username="bob", password="pw")
        self.stranger = User.objects.create_user(username="carol", password="pw")

    def _file(self, name="report.txt", parent=None):
        return tree.create_file(
            self.owner, name, parent, content=ContentFile(b"bytes", name=name)
        )

    def _share(self, node):
        FileShare.objects.create(
            file=node, shared_by=self.owner, shared_with=self.friend
        )

    def _doing(self, action):
        """Run *action* to its commit, holding what would follow the files."""
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            return action()

    def _told(self, user, event_type=DELETED):
        entries, _position = read_user_events(SLUG, user.pk)
        return [event for _at, event in entries if event["type"] == event_type]

    def _subjects(self, user, event_type=DELETED):
        return [event["subject"] for event in self._told(user, event_type)]

    def _trashed(self, node):
        self._doing(lambda: trash.soft_delete(node, acting_user=self.owner))
        node.refresh_from_db()
        return node

    def _trashed_long_ago(self, *nodes):
        for node in nodes:
            self._doing(
                lambda node=node: trash.soft_delete(node, acting_user=self.owner)
            )
        File.objects.filter(pk__in=[node.pk for node in nodes]).update(
            deleted_at=timezone.now() - timedelta(days=90)
        )


class TrashedTests(DeletionAnnouncementTestCase):
    def test_a_trashed_file_is_announced_to_who_reached_it(self):
        node = self._file()
        self._share(node)

        self._doing(lambda: trash.trash_item(self.owner, node))

        for user in (self.owner, self.friend):
            (event,) = self._told(user, TRASHED)
            self.assertEqual(event["subject"], str(node.pk))
            self.assertEqual(event["actor"]["username"], "alice")
        self.assertEqual(self._told(self.stranger, TRASHED), [])

    def test_a_reader_is_told_of_the_whole_trip_through_the_trash(self):
        """It used to hear of a file back from a trash it never saw it enter."""
        node = self._doing(self._file)

        self._doing(lambda: trash.trash_item(self.owner, node))
        node.refresh_from_db()
        self._doing(lambda: trash.restore_item(self.owner, node))

        entries, _position = read_user_events(SLUG, self.owner.pk)
        self.assertEqual(
            [event["type"] for _at, event in entries],
            ["files.file.created", TRASHED, "files.file.restored"],
        )


class DeletedByHandTests(DeletionAnnouncementTestCase):
    def test_a_purged_file_is_announced_to_who_reached_it(self):
        node = self._file()
        self._share(node)
        uuid = str(node.pk)
        self._doing(lambda: trash.soft_delete(node, acting_user=self.owner))
        node.refresh_from_db()

        self._doing(lambda: trash.purge_item(self.owner, node))

        self.assertFalse(File.objects.filter(pk=uuid).exists())
        for user in (self.owner, self.friend):
            (event,) = self._told(user)
            self.assertEqual(event["subject"], uuid)
            self.assertEqual(event["data"]["uuid"], uuid)
            self.assertEqual(event["actor"]["username"], "alice")
        self.assertEqual(self._told(self.stranger), [])

    def test_a_folder_speaks_for_all_it_held(self):
        folder = tree.create_folder(self.owner, "Docs")
        self._file(parent=folder)
        self._file("notes.txt", parent=folder)
        uuid = str(folder.pk)
        self._doing(lambda: trash.soft_delete(folder, acting_user=self.owner))
        folder.refresh_from_db()

        self._doing(lambda: trash.purge_item(self.owner, folder))

        self.assertEqual([event["subject"] for event in self._told(self.owner)], [uuid])

    def test_a_deletion_that_fails_is_not_announced(self):
        node = self._file()
        self._doing(lambda: trash.soft_delete(node, acting_user=self.owner))
        node.refresh_from_db()

        with patch.object(File, "delete", side_effect=OSError):
            with self.assertRaises(OSError):
                self._doing(lambda: trash.purge_item(self.owner, node))

        self.assertEqual(self._told(self.owner), [])

    def test_taking_back_rows_nobody_was_told_of_announces_nothing(self):
        """A copy or an extraction that failed halfway: nothing of it was
        announced, so nothing is announced gone."""
        node = self._file()

        self._doing(lambda: hard_delete_tree(node))

        self.assertEqual(self._told(self.owner), [])

    def test_a_file_moved_onto_another_is_announced_gone(self):
        """The file it replaces keeps its row; the moved one's is deleted."""
        folder = tree.create_folder(self.owner, "Docs")
        target = self._file(parent=folder)
        source = self._file()
        gone = str(source.pk)

        self._doing(lambda: move_content_from(target, source, acting_user=self.owner))

        self.assertEqual([event["subject"] for event in self._told(self.owner)], [gone])


class DeletedByTheServerTests(DeletionAnnouncementTestCase):
    def test_the_retention_purge_announces_each_item_it_removes(self):
        loose = self._file("loose.txt")
        folder = tree.create_folder(self.owner, "Docs")
        self._file(parent=folder)
        kept = self._file("kept.txt")
        self._share(loose)
        self._trashed_long_ago(loose, folder)
        File.objects.filter(parent=folder).update(
            deleted_at=timezone.now() - timedelta(days=90)
        )
        expected = {str(loose.pk), str(folder.pk)}

        self._doing(lambda: purge_trash.apply().get())

        self.assertTrue(File.objects.filter(pk=kept.pk).exists())
        told = self._told(self.owner)
        self.assertEqual({event["subject"] for event in told}, expected)
        self.assertEqual(len(told), 2)
        # The server did it by itself.
        self.assertEqual({event["actor"] for event in told}, {None})
        self.assertEqual(
            [event["subject"] for event in self._told(self.friend)], [str(loose.pk)]
        )

    def test_the_purge_command_announces_too(self):
        node = self._file()
        uuid = str(node.pk)
        self._trashed_long_ago(node)

        self._doing(lambda: call_command("purge_trash", days=30, verbosity=0))

        self.assertEqual([event["subject"] for event in self._told(self.owner)], [uuid])

    def test_a_row_left_in_place_is_not_announced(self):
        """One restored while the purge runs stops matching and stays."""
        gone = self._file("gone.txt")
        restored = self._file("restored.txt")
        self._trashed_long_ago(gone, restored)
        expired = File.objects.filter(deleted_at__isnull=False)

        def delete_only_one(queryset):
            File.objects.filter(pk=gone.pk).delete()

        with patch.object(hard_delete, "hard_delete_in_batches", delete_only_one):
            self._doing(lambda: delete_for_good_in_batches(expired))

        self.assertEqual(
            [event["subject"] for event in self._told(self.owner)], [str(gone.pk)]
        )


class ReachedApartTests(DeletionAnnouncementTestCase):
    """Access is per node: the friend reaches a file in a folder they do not
    see. What happens to the folder happens to their file, and the folder's
    event never reaches them."""

    def setUp(self):
        super().setUp()
        self.folder = tree.create_folder(self.owner, "Private")
        self.shared = self._file("shared.txt", parent=self.folder)
        self._file("mine.txt", parent=self.folder)
        self._share(self.shared)
        self.folder_uuid = str(self.folder.pk)
        self.shared_uuid = str(self.shared.pk)

    def test_a_trashed_folder_tells_who_reaches_one_file_of_it_of_that_file(self):
        self._doing(lambda: trash.trash_item(self.owner, self.folder))

        self.assertEqual(self._subjects(self.friend, TRASHED), [self.shared_uuid])
        # One event for who sees the folder: it speaks for all it holds.
        self.assertEqual(self._subjects(self.owner, TRASHED), [self.folder_uuid])

    def test_a_restored_folder_tells_them_their_file_is_back(self):
        self._trashed(self.folder)

        self._doing(lambda: trash.restore_item(self.owner, self.folder))

        self.assertEqual(self._subjects(self.friend, RESTORED), [self.shared_uuid])
        self.assertEqual(self._subjects(self.owner, RESTORED), [self.folder_uuid])

    def test_a_purged_folder_tells_them_their_file_is_gone(self):
        self._trashed(self.folder)

        self._doing(lambda: trash.purge_item(self.owner, self.folder))

        self.assertEqual(self._subjects(self.friend), [self.shared_uuid])
        self.assertEqual(self._subjects(self.owner), [self.folder_uuid])

    def test_the_retention_purge_tells_them_too(self):
        self._trashed(self.folder)
        File.objects.filter(deleted_at__isnull=False).update(
            deleted_at=timezone.now() - timedelta(days=90)
        )

        self._doing(lambda: purge_trash.apply().get())

        self.assertEqual(self._subjects(self.friend), [self.shared_uuid])
        self.assertEqual(self._subjects(self.owner), [self.folder_uuid])

    def test_a_batch_naming_the_folder_alone_tells_them_too(self):
        """An admin deleting one folder: its content goes by cascade, named
        by nothing."""
        only_the_folder = File.objects.filter(pk=self.folder.pk)

        self._doing(lambda: delete_for_good_in_batches(only_the_folder))

        self.assertFalse(File.objects.filter(pk=self.shared_uuid).exists())
        self.assertEqual(self._subjects(self.friend), [self.shared_uuid])
        self.assertEqual(self._subjects(self.owner), [self.folder_uuid])

    def test_a_share_taken_back_before_the_event_goes_out_tells_nobody(self):
        """Who is told is read when the event goes out, not when the folder
        was: the write and the commit are not the same moment."""
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            trash.trash_item(self.owner, self.folder)
            FileShare.objects.filter(file=self.shared).delete()

        self.assertEqual(self._subjects(self.friend, TRASHED), [])
        self.assertEqual(self._subjects(self.owner, TRASHED), [self.folder_uuid])

    def test_someone_who_reaches_the_folder_too_is_told_once(self):
        self._share(self.folder)

        self._doing(lambda: trash.trash_item(self.owner, self.folder))

        self.assertEqual(self._subjects(self.friend, TRASHED), [self.folder_uuid])


class FoldersBroughtBackTests(DeletionAnnouncementTestCase):
    def test_restoring_a_file_announces_the_folders_that_come_back_for_it(self):
        """They are live again, and alone: what else they held stays in the
        trash, which a reader told only of the file would not know."""
        outer = tree.create_folder(self.owner, "Outer")
        inner = tree.create_folder(self.owner, "Inner", outer)
        node = self._file(parent=inner)
        left_behind = self._file("other.txt", parent=inner)
        self._trashed(outer)
        node.refresh_from_db()

        self._doing(lambda: trash.restore_item(self.owner, node))

        told = {
            event["subject"]: event["data"]["is_recursive"]
            for event in self._told(self.owner, RESTORED)
        }
        self.assertEqual(
            told, {str(node.pk): True, str(inner.pk): False, str(outer.pk): False}
        )
        left_behind.refresh_from_db()
        self.assertIsNotNone(left_behind.deleted_at)

    def test_a_folder_restored_itself_brings_back_what_it_held(self):
        folder = tree.create_folder(self.owner, "Docs")
        self._file(parent=folder)
        self._trashed(folder)

        self._doing(lambda: trash.restore_item(self.owner, folder))

        (event,) = self._told(self.owner, RESTORED)
        self.assertEqual(event["subject"], str(folder.pk))
        self.assertIs(event["data"]["is_recursive"], True)


class ShortcutsGoneWithTheirTargetTests(DeletionAnnouncementTestCase):
    def test_a_shortcut_elsewhere_is_announced_gone_with_its_target(self):
        node = self._file()
        self._share(node)
        shortcut = self._doing(lambda: create_shortcut(self.friend, node))
        uuid = str(node.pk)
        gone = {uuid, str(shortcut.pk)}
        self._trashed(node)

        self._doing(lambda: trash.purge_item(self.owner, node))

        self.assertFalse(File.objects.filter(pk=shortcut.pk).exists())
        self.assertEqual(set(self._subjects(self.friend)), gone)
        # The owner never saw the friend's shortcut.
        self.assertEqual(self._subjects(self.owner), [uuid])

    def test_a_shortcut_inside_what_goes_is_spoken_for_by_its_folder(self):
        folder = tree.create_folder(self.owner, "Docs")
        node = self._file(parent=folder)
        self._doing(lambda: create_shortcut(self.owner, node, folder, name="link"))
        uuid = str(folder.pk)
        self._trashed(folder)

        self._doing(lambda: trash.purge_item(self.owner, folder))

        self.assertEqual(self._subjects(self.owner), [uuid])


class DeletionCutShortTests(DeletionAnnouncementTestCase):
    def setUp(self):
        super().setUp()
        self.folder = tree.create_folder(self.owner, "Docs")
        self.first = self._file("first.txt", parent=self.folder)
        self.second = self._file("second.txt", parent=self.folder)
        self._trashed(self.folder)

    def _delete_one_then_fail(self, pks, still_matching=None):
        File.objects.filter(pk=self.first.pk).delete()
        raise OSError("disk")

    def test_what_went_before_a_failure_is_announced(self):
        """Its batch committed: the rows are gone, and nobody would be told."""
        with patch.object(
            hard_delete, "_delete_pks_in_batches", self._delete_one_then_fail
        ):
            with self.assertRaises(OSError):
                self._doing(lambda: delete_for_good(self.folder))

        self.assertTrue(File.objects.filter(pk=self.folder.pk).exists())
        self.assertEqual(self._subjects(self.owner), [str(self.first.pk)])

    def test_someone_the_folder_alone_is_shared_with_is_not_told_of_what_it_held(self):
        """They reach the folder, not what is inside: a file the purge took
        from a folder that stays is none of theirs to hear of."""
        self._share(self.folder)
        expired = File.objects.filter(deleted_at__isnull=False)

        def delete_one(queryset):
            File.objects.filter(pk=self.first.pk).delete()

        with patch.object(hard_delete, "hard_delete_in_batches", delete_one):
            self._doing(lambda: delete_for_good_in_batches(expired))

        self.assertEqual(self._subjects(self.friend), [])
        self.assertEqual(self._subjects(self.owner), [str(self.first.pk)])

    def test_an_announcement_that_fails_leaves_the_deletion_as_it_went(self):
        """Done is done: the caller is not told a deletion failed because
        the people around the file could not be."""
        with (
            patch.object(hard_delete._Leaving, "announce", side_effect=RuntimeError),
            self.assertLogs(hard_delete.logger, "ERROR"),
        ):
            self._doing(lambda: delete_for_good(self.folder))

        self.assertFalse(File.objects.filter(pk=self.first.pk).exists())

    def test_a_deletion_rolled_back_announces_nothing(self):
        def in_a_transaction():
            with transaction.atomic():
                delete_for_good(self.folder)

        with patch.object(
            hard_delete, "_delete_pks_in_batches", self._delete_one_then_fail
        ):
            with self.assertRaises(OSError):
                self._doing(in_a_transaction)

        self.assertTrue(File.objects.filter(pk=self.first.pk).exists())
        self.assertEqual(self._subjects(self.owner), [])

    def test_a_purge_that_leaves_a_folder_announces_what_it_took_from_it(self):
        """The folder was restored between two batches: it stays, and what
        the purge had already deleted from it is announced by itself."""
        expired = File.objects.filter(deleted_at__isnull=False)

        def delete_one(queryset):
            File.objects.filter(pk=self.first.pk).delete()

        with patch.object(hard_delete, "hard_delete_in_batches", delete_one):
            self._doing(lambda: delete_for_good_in_batches(expired))

        self.assertEqual(self._subjects(self.owner), [str(self.first.pk)])


class ExtractionTakenBackTests(DeletionAnnouncementTestCase):
    """Every node an extraction creates is announced as it lands, so one that
    fails has to say they are gone."""

    def setUp(self):
        super().setUp()
        self.dest = tree.create_folder(self.owner, "Dest")
        self.created = {}
        post_save.connect(self._note, sender=File)
        self.addCleanup(post_save.disconnect, self._note, sender=File)

    def _note(self, sender, instance, created, **kwargs):
        if created:
            self.created[instance.name] = str(instance.pk)

    def _failing_archive(self, *names):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name in (*names, "../refused.txt"):
                archive.writestr(zipfile.ZipInfo(name), b"x")
        node = tree.create_file(
            self.owner,
            "archive.zip",
            content=ContentFile(buffer.getvalue(), name="archive.zip"),
        )
        File.objects.filter(pk=node.pk).update(type="zip")
        node.refresh_from_db()
        return node

    def _extract(self, archive):
        with self.assertRaises(ValueError):
            extract_zip(archive, self.dest, acting_user=self.owner)

    def test_what_it_had_created_is_announced_gone(self):
        archive = self._failing_archive("loose.txt", "new/one.txt", "new/two.txt")

        self._doing(lambda: self._extract(archive))

        # The created folder speaks for the files it held.
        self.assertCountEqual(
            self._subjects(self.owner),
            [self.created["loose.txt"], self.created["new"]],
        )
        for event in self._told(self.owner):
            self.assertEqual(event["actor"]["username"], "alice")

    def test_a_folder_it_leaves_in_place_does_not_speak_for_the_files(self):
        archive = self._failing_archive("new/one.txt")

        def add_beside(sender, instance, created, **kwargs):
            if created and instance.name == "one.txt":
                self._file("theirs.txt", parent=instance.parent)

        post_save.connect(add_beside, sender=File, weak=False)
        self.addCleanup(post_save.disconnect, add_beside, sender=File)

        self._doing(lambda: self._extract(archive))

        self.assertTrue(File.objects.filter(pk=self.created["new"]).exists())
        self.assertEqual(self._subjects(self.owner), [self.created["one.txt"]])


class CommittedBatchTests(TransactionTestCase):
    """No transaction around the test: each batch really commits, as it does
    for the retention purge."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user(username="alice", password="pw")
        self.folder = tree.create_folder(self.owner, "Docs")
        for name in ("first.txt", "second.txt"):
            tree.create_file(
                self.owner, name, self.folder, content=ContentFile(b"x", name=name)
            )
        with held_subscribers():
            trash.soft_delete(self.folder, acting_user=self.owner)
        self.folder.refresh_from_db()

    def test_a_batch_that_committed_before_a_failure_is_announced(self):
        children = set(
            File.objects.filter(parent=self.folder).values_list("pk", flat=True)
        )
        deleted = []

        def fail_on_the_second(sender, instance, **kwargs):
            if deleted:
                raise OSError("disk")
            deleted.append(instance.pk)

        pre_delete.connect(fail_on_the_second, sender=File)
        self.addCleanup(pre_delete.disconnect, fail_on_the_second, sender=File)

        with (
            held_subscribers(),
            patch.object(hard_delete, "HARD_DELETE_BATCH_SIZE", 1),
            self.assertRaises(OSError),
        ):
            delete_for_good(self.folder)

        left = set(File.objects.filter(parent=self.folder).values_list("pk", flat=True))
        (gone,) = children - left
        entries, _position = read_user_events(SLUG, self.owner.pk)
        told = [event["subject"] for _at, event in entries if event["type"] == DELETED]
        self.assertEqual(told, [str(gone)])
        self.assertTrue(File.objects.filter(pk=self.folder.pk).exists())
