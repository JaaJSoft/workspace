"""The sweep of the blobs no row names (``services/orphan_blobs.py``)."""

from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.services import orphan_blobs, trash
from workspace.files.services.content_writes import update_content
from workspace.files.tasks import purge_orphan_blobs
from workspace.files.tests.object_storage import ObjectStorageTestCase


class OrphanBlobSweepTests(ObjectStorageTestCase):
    def later(self):
        """A moment by which everything stored so far is old enough to go."""
        return timezone.now() + orphan_blobs.ORPHAN_AFTER + timedelta(hours=1)

    def orphan(self, key="blobs/01999999-0000-7000-8000-000000000000"):
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=b"nobody's")
        return key

    def test_a_blob_no_row_names_goes(self):
        kept = self.upload("doc.txt", b"kept")
        self.orphan()

        purged = orphan_blobs.purge_orphans(now=self.later())

        self.assertEqual(purged, 1)
        self.assertEqual(self.keys(), [kept.content.name])
        self.assertEqual(self.read(kept), b"kept")

    def test_a_trashed_file_s_blob_stays(self):
        f = self.upload("doc.txt", b"trashed")
        trash.soft_delete(f)

        self.assertEqual(orphan_blobs.purge_orphans(now=self.later()), 0)
        self.assertEqual(self.read(f), b"trashed")

    def test_a_blob_just_stored_stays(self):
        """Its request may be about to write the row that names it."""
        key = self.orphan()

        self.assertEqual(orphan_blobs.purge_orphans(), 0)
        self.assertEqual(self.keys(), [key])

    def test_only_opaque_keys_are_swept(self):
        """What no row names under the tree layout's roots is for
        ``verify_file_storage`` to list, never deleted on a guess."""
        key = self.orphan("files/users/alice/dropped.txt")

        self.assertEqual(orphan_blobs.purge_orphans(now=self.later()), 0)
        self.assertEqual(self.keys(), [key])

    def test_nothing_stored_yet(self):
        self.assertEqual(orphan_blobs.purge_orphans(now=self.later()), 0)

    def test_what_a_rolled_back_write_stored_goes(self):
        f = self.upload("doc.txt", b"old")
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            update_content(f, ContentFile(b"new", name="doc.txt"))
            transaction.set_rollback(True)
        self.assertEqual(len(self.keys()), 2)

        purged = orphan_blobs.purge_orphans(now=self.later())

        self.assertEqual(purged, 1)
        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"old")

    def test_more_blobs_than_one_lookup_takes(self):
        kept = [self.upload(f"{n}.txt", b"kept") for n in range(3)]
        orphans = [
            self.orphan(f"blobs/01999999-0000-7000-8000-00000000000{n}")
            for n in range(3)
        ]
        original = orphan_blobs._LOOKUP_BATCH
        orphan_blobs._LOOKUP_BATCH = 2
        self.addCleanup(setattr, orphan_blobs, "_LOOKUP_BATCH", original)

        found = orphan_blobs.find_orphans(now=self.later())

        self.assertEqual(sorted(found), orphans)
        self.assertEqual(len(self.keys()), len(kept) + len(orphans))

    def test_the_task_reports_what_it_removed(self):
        self.orphan()

        # Nothing is a day old yet: the task leaves it.
        self.assertEqual(purge_orphan_blobs(), {"purged": 0})


class NoOpaqueKeysTests(IsolatedMediaRootMixin, TestCase):
    def test_a_storage_that_holds_none_has_nothing_to_sweep(self):
        later = timezone.now() + orphan_blobs.ORPHAN_AFTER + timedelta(hours=1)

        self.assertEqual(orphan_blobs.purge_orphans(now=later), 0)
