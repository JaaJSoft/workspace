"""Writes to what a vault holds, raced by another connection.

A folder tree and the entries filed in it are checked as a whole and written
one row at a time, so every such write takes the lock of its vault before it
reads. These tests let one write get as far as holding that lock, start the
other, and commit the first once the second is seen waiting.

PostgreSQL only: in production SQLite serializes writers with BEGIN IMMEDIATE,
but the test database is a shared-cache in-memory one, whose table locks refuse
a second connection instead of making it wait.
"""

import threading
from datetime import timedelta
from unittest import skipUnless

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from workspace.common.tests.races import another_connection_waits_on_a_lock, in_thread
from workspace.users.services.settings import set_setting
from workspace.vault.models import EntryType, VaultEntry, VaultFolder, VaultTag
from workspace.vault.services import trash
from workspace.vault.services.entries import (
    entry_queryset,
    stored_entry_data,
    update_entry,
)
from workspace.vault.services.folders import FolderInsideItself, update_folder
from workspace.vault.services.removals import (
    ENTRIES_DIFFER,
    ContentsChanged,
    delete_folders,
    delete_tags,
)
from workspace.vault.tests.factories import (
    entry_signature,
    folder_signature,
    make_account,
    make_vault,
    sealed,
)

ON_POSTGRES = skipUnless(
    connection.vendor == "postgresql", "row locks and snapshots of PostgreSQL"
)


class VaultRaceCase(TransactionTestCase):
    def setUp(self):
        self.user, self.signer, self.identity = make_account("owner")
        self.vault = make_vault(self.user)
        self.first = self._folder("AQID")
        self.second = self._folder("AQIE")

    def _folder(self, name):
        return VaultFolder.objects.create(
            vault=self.vault, encrypted_name=sealed(name), metadata_sig="AQ"
        )

    def _entry(self, folder=None):
        return VaultEntry.objects.create(
            vault=self.vault,
            folder=folder,
            type=EntryType.LOGIN,
            encrypted_name=sealed("AQIF"),
            metadata_sig="AQ",
        )

    def _rewrite(self, entry, **changes):
        """Store *changes* of *entry* the way a client does: read, signed."""
        stored = entry_queryset().get(pk=entry.pk)
        signed = {"folder": stored.folder_id, "tags": [], "fields": {}} | changes
        data = stored_entry_data(stored) | {
            **changes,
            "expected_sig": stored.metadata_sig,
            "metadata_sig": entry_signature(
                self.signer, self.identity, stored, **signed
            ),
        }
        update_entry(self.user, self.identity, stored, data)

    def _held_then_committed(self, write):
        """Run *write* in a thread, hold its transaction open until another
        connection waits on a lock, then commit. Answers the thread, whose
        join raises what the write raised, the event set once the write is
        done, and what it saw."""
        written, outcome = threading.Event(), {}

        def run():
            try:
                with transaction.atomic():
                    write()
                    written.set()
                    outcome["other_waited"] = another_connection_waits_on_a_lock()
            finally:
                written.set()

        thread = in_thread(run)
        # Also when the test fails before it joins: the write holds a
        # transaction open, which must end before the database is flushed.
        self.addCleanup(thread.join)
        return thread, written, outcome


@ON_POSTGRES
class FolderDeletionRaceTests(VaultRaceCase):
    def test_an_entry_moved_between_two_folders_being_deleted_does_not_deadlock(self):
        """The move locks the entry and checks its new folder when it commits;
        the deletion locks the folders and then rewrites the entry. Taken in
        those two orders they wait on each other, and the database aborts
        one. Both take the vault's lock first, so the deletion waits for the
        move and then finds the entry where the move left it."""
        entry = self._entry(self.first)
        without_a_folder = entry_signature(
            self.signer, self.identity, entry, folder=None, tags=[], fields={}
        )

        thread, moved, outcome = self._held_then_committed(
            lambda: self._rewrite(entry, folder=self.second.pk)
        )
        self.assertTrue(moved.wait(10))
        delete_folders(
            self.identity,
            list(VaultFolder.objects.filter(pk__in=[self.first.pk, self.second.pk])),
            {entry.uuid: without_a_folder},
        )
        thread.join()

        self.assertEqual(outcome, {"other_waited": True})
        self.assertFalse(VaultFolder.objects.exists())
        entry.refresh_from_db()
        self.assertIsNone(entry.folder_id)
        self.assertEqual(entry.metadata_sig, without_a_folder)


@ON_POSTGRES
class TagDeletionRaceTests(VaultRaceCase):
    def test_a_tag_given_to_an_entry_while_it_is_deleted_is_kept(self):
        """The link is not committed yet, so a deletion that did not wait
        would see no carrier, delete the tag, and leave the entry signed over
        a tag that is gone - or fail its commit on the foreign key."""
        tag = VaultTag.objects.create(
            vault=self.vault, encrypted_name=sealed("AQIG"), metadata_sig="AQ"
        )
        entry = self._entry()

        thread, tagged, outcome = self._held_then_committed(
            lambda: self._rewrite(entry, tags=[tag.pk])
        )
        self.assertTrue(tagged.wait(10))
        with self.assertRaises(ContentsChanged) as refused:
            delete_tags(self.identity, [tag], {})
        thread.join()

        self.assertEqual(outcome, {"other_waited": True})
        self.assertEqual(refused.exception.reason, ENTRIES_DIFFER)
        self.assertEqual(list(entry.tags.all()), [tag])


@ON_POSTGRES
class FolderMoveRaceTests(VaultRaceCase):
    def _move(self, folder, parent):
        stored = VaultFolder.objects.select_related("vault").get(pk=folder.pk)
        update_folder(
            self.user,
            self.identity,
            stored,
            {"parent": parent.pk},
            folder_signature(self.signer, self.identity, stored, parent=parent.pk),
            stored.metadata_sig,
        )

    def test_two_folders_moved_under_each_other_never_form_a_cycle(self):
        """Each move is right alone. The second waits for the first, then
        reads a tree in which its new parent already sits below it."""
        thread, moved, outcome = self._held_then_committed(
            lambda: self._move(self.first, self.second)
        )
        self.assertTrue(moved.wait(10))
        with self.assertRaises(FolderInsideItself):
            self._move(self.second, self.first)
        thread.join()

        self.assertEqual(outcome, {"other_waited": True})
        self.assertEqual(
            dict(VaultFolder.objects.values_list("pk", "parent_id")),
            {self.first.pk: self.second.pk, self.second.pk: None},
        )


@ON_POSTGRES
class TrashPurgeRaceTests(VaultRaceCase):
    def test_an_entry_being_restored_as_the_purge_reaches_it_is_kept(self):
        """The restore is not committed yet, so the purge still lists the
        entry as expired. It waits for the row, then finds it restored."""
        set_setting(self.user, "vault", "trash_retention_days", 7)
        entry = self._entry()
        VaultEntry.objects.filter(pk=entry.pk).update(
            deleted_at=timezone.now() - timedelta(days=8)
        )

        thread, restored, outcome = self._held_then_committed(
            lambda: trash.restore([entry.pk])
        )
        self.assertTrue(restored.wait(10))
        purged = trash.purge_expired()
        thread.join()

        self.assertEqual(outcome, {"other_waited": True})
        self.assertEqual(purged, 0)
        entry.refresh_from_db()
        self.assertIsNone(entry.deleted_at)
