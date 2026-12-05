"""A file gone for good is announced: to who reached it, once for what it held,
and whoever or whatever deleted it."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from workspace.core.sse_registry import read_user_events
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.models import File, FileShare
from workspace.files.services import hard_delete, trash, tree
from workspace.files.services.content_writes import move_content_from
from workspace.files.services.hard_delete import (
    delete_for_good_in_batches,
    hard_delete_tree,
)
from workspace.files.sse_provider import SLUG
from workspace.files.tasks import purge_trash

User = get_user_model()

DELETED = "files.file.deleted"
TRASHED = "files.file.trashed"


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

        with patch.object(hard_delete, "hard_delete_tree", side_effect=OSError):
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
