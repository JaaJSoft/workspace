import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.common.search import fts5_available
from workspace.common.task_priority import LOW_PRIORITY
from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.common.tests.task_queue import queued_tasks
from workspace.core.events import subscriber_name
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.subscribers import by_subscriber, held_subscribers
from workspace.files.models import (
    File,
    FileFavorite,
    FileTag,
    GroupStorageQuota,
    SearchIndexState,
    Tag,
)
from workspace.files.services import quota, trash, tree
from workspace.files.services.processors import run_pipeline_on_event
from workspace.files.services.search_events import index_on_event
from workspace.imports.importers.base import ImportContext, JobFailed, Outcome
from workspace.imports.importers.files import FilesImporter
from workspace.imports.models import ImportConnection, ImportJob, ImportJobItem
from workspace.imports.providers.base import RemoteEntry

from .fakes import FakeFileSource, fake_provider

User = get_user_model()

MTIME = datetime(2024, 3, 1, 12, 0, tzinfo=UTC)


def _tree():
    return {
        "/": [
            RemoteEntry(id="/Docs", name="Docs", is_dir=True),
            RemoteEntry(
                id="/readme.txt",
                name="readme.txt",
                is_dir=False,
                size=9,
                etag="e1",
                modified_at=MTIME,
                mime_type="text/plain",
            ),
        ],
        "/Docs": [
            RemoteEntry(
                id="/Docs/report.pdf",
                name="report.pdf",
                is_dir=False,
                size=5,
                etag="e2",
            ),
            RemoteEntry(id="/Docs/Archive", name="Archive", is_dir=True),
        ],
        "/Docs/Archive": [
            RemoteEntry(
                id="/Docs/Archive/old.txt",
                name="old.txt",
                is_dir=False,
                size=3,
                etag="e3",
            ),
        ],
    }


class ImporterTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.provider = fake_provider()
        self.provider.tree = _tree()
        self.conn = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Nextcloud",
            base_url="https://x/dav",
            username="a",
        )
        self.importer = FilesImporter()

    def tearDown(self):
        cache.clear()

    def _job(self, **options):
        # One live job per connection: the previous one is over by now.
        ImportJob.objects.filter(connection=self.conn).update(
            status=ImportJob.Status.COMPLETED
        )
        return ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            options={"files": options},
            status=ImportJob.Status.RUNNING,
        )

    def _run(self, job, deadline=None):
        ctx = ImportContext(job, self.provider, self.importer, deadline=deadline)
        return self.importer.run(ctx)

    def _files(self):
        return {
            f.name: f
            for f in File.objects.filter(owner=self.user, deleted_at__isnull=True)
        }

    def _path(self, file_obj):
        parts = []
        while file_obj is not None:
            parts.append(file_obj.name)
            file_obj = file_obj.parent
        return "/".join(reversed(parts))


class FilesImporterTests(ImporterTestCase):
    def test_imports_the_tree_under_a_root_folder(self):
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)

        files = self._files()
        self.assertEqual(
            {self._path(f) for f in files.values()},
            {
                "Nextcloud import",
                "Nextcloud import/readme.txt",
                "Nextcloud import/Docs",
                "Nextcloud import/Docs/report.pdf",
                "Nextcloud import/Docs/Archive",
                "Nextcloud import/Docs/Archive/old.txt",
            },
        )
        with files["readme.txt"].content.open("rb") as fh:
            self.assertEqual(fh.read(), b"content of readme.txt")
        self.assertEqual(files["readme.txt"].size, len(b"content of readme.txt"))
        self.assertEqual(files["readme.txt"].updated_at, MTIME)

        stats = job.stats["files"]
        self.assertEqual(stats["phase"], "done")
        self.assertEqual(stats["total_files"], 3)
        self.assertEqual(stats["total_bytes"], 17)
        self.assertNotIn("plan_stack", stats)
        self.assertNotIn("copy_stack", stats)
        self.assertEqual(stats["files"], 3)
        self.assertEqual(stats["folders"], 3)  # root + Docs + Archive
        self.assertTrue(stats["planned"])
        self.assertEqual(stats["root_folder"], str(files["Nextcloud import"].uuid))

        items = {i.remote_id: i for i in ImportJobItem.objects.filter(job=job)}
        self.assertEqual(
            set(items),
            {
                "/readme.txt",
                "/Docs/report.pdf",
                "/Docs/Archive/old.txt",
                # Folders are recorded too, for the metadata phase to map
                # favorites and tags back onto them.
                "/Docs",
                "/Docs/Archive",
            },
        )
        self.assertEqual(items["/Docs"].target_uuid, files["Docs"].uuid)
        self.assertEqual(items["/Docs"].remote_etag, "")
        self.assertEqual(items["/readme.txt"].status, ImportJobItem.Status.DONE)
        self.assertEqual(items["/readme.txt"].target_uuid, files["readme.txt"].uuid)
        self.assertEqual(items["/readme.txt"].remote_etag, "e1")
        self.assertTrue(self.provider.last_source.closed)

    def test_source_path_and_destination_without_root_folder(self):
        dest = tree.create_folder(self.user, "Inbox")
        job = self._job(
            source_path="/Docs", destination=str(dest.uuid), create_root_folder=False
        )
        self._run(job)
        self.assertEqual(
            {self._path(f) for f in self._files().values()},
            {"Inbox", "Inbox/report.pdf", "Inbox/Archive", "Inbox/Archive/old.txt"},
        )

    def test_same_name_folders_are_reused(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        tree.create_folder(self.user, "Docs", root)
        self._run(self._job())
        self.assertEqual(
            File.objects.filter(
                owner=self.user, node_type=File.NodeType.FOLDER
            ).count(),
            3,
        )

    def test_conflict_rename_is_the_default(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        tree.create_file(self.user, "readme.txt", root, content=ContentFile(b"mine"))
        job = self._job()
        self._run(job)
        names = sorted(
            f.name
            for f in File.objects.filter(parent=root, node_type=File.NodeType.FILE)
        )
        self.assertEqual(names, ["readme (Copy).txt", "readme.txt"])
        self.assertEqual(job.stats["files"]["files"], 3)

    def test_conflict_skip(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        job = self._job(on_conflict="skip")
        self._run(job)
        mine.refresh_from_db()
        with mine.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"mine")
        self.assertEqual(job.stats["files"]["skipped"], 1)
        self.assertEqual(job.stats["files"]["files"], 2)
        item = ImportJobItem.objects.get(job=job, remote_id="/readme.txt")
        self.assertEqual(item.status, ImportJobItem.Status.SKIPPED)
        self.assertEqual(item.target_uuid, mine.uuid)

    def test_conflict_replace(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        self._run(self._job(on_conflict="replace"))
        mine.refresh_from_db()
        with mine.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"content of readme.txt")
        self.assertEqual(
            File.objects.filter(parent=root, node_type=File.NodeType.FILE).count(), 1
        )

    def test_conflict_replace_leaves_a_locked_file_alone(self):
        """An import never writes over a file somebody has open in an editor.

        The row write carries the lock predicate, so the refusal costs the one
        entry rather than the job - the next run picks it up again.
        """
        holder = User.objects.create_user(
            username="holder", email="holder@test.com", password="pw"
        )
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        now = timezone.now()
        File.objects.filter(pk=mine.pk).update(
            locked_by=holder, locked_at=now, lock_expires_at=now + timedelta(minutes=5)
        )

        job = self._job(on_conflict="replace")
        self._run(job)

        mine.refresh_from_db()
        with mine.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"mine")
        self.assertEqual(job.stats["files"]["failed"], 1)
        item = ImportJobItem.objects.get(job=job, remote_id="/readme.txt")
        self.assertEqual(item.status, ImportJobItem.Status.FAILED)
        self.assertIn("editor", item.error)

    @override_settings(IMPORTS_MAX_CONSECUTIVE_ERRORS=1)
    def test_a_locked_file_does_not_count_against_the_error_threshold(self):
        """A file being edited is not a sign the remote server is down.

        The threshold exists to stop a job hammering an unreachable remote;
        counting a lock towards it would abort a whole import over files that
        happen to be open, and blame the remote for it.
        """
        holder = User.objects.create_user(
            username="holder2", email="holder2@test.com", password="pw"
        )
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        now = timezone.now()
        File.objects.filter(pk=mine.pk).update(
            locked_by=holder, locked_at=now, lock_expires_at=now + timedelta(minutes=5)
        )

        job = self._job(on_conflict="replace")
        self.assertEqual(self._run(job), Outcome.DONE)

        self.assertEqual(job.stats["files"]["failed"], 1)
        # The rest of the import went through rather than dying with it.
        self.assertEqual(job.stats["files"]["files"], 2)

    @override_settings(IMPORTS_MAX_CONSECUTIVE_ERRORS=1)
    def test_a_file_trashed_while_it_is_replaced_costs_only_that_entry(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        download = FilesImporter._download

        @contextmanager
        def trashed_while_downloading(importer, source, entry, name):
            if name == "readme.txt":
                trash.soft_delete(File.objects.get(pk=mine.pk), acting_user=self.user)
            with download(importer, source, entry, name) as content:
                yield content

        job = self._job(on_conflict="replace")
        with patch.object(FilesImporter, "_download", trashed_while_downloading):
            self.assertEqual(self._run(job), Outcome.DONE)

        mine.refresh_from_db()
        self.assertIsNotNone(mine.deleted_at)
        with mine.content.open("rb") as fh:
            self.assertEqual(fh.read(), b"mine")
        self.assertEqual(job.stats["files"]["failed"], 1)
        self.assertEqual(job.stats["files"]["files"], 2)
        item = ImportJobItem.objects.get(job=job, remote_id="/readme.txt")
        self.assertEqual(item.status, ImportJobItem.Status.FAILED)
        self.assertIn("deleted", item.error)

    def test_second_run_only_imports_what_changed(self):
        self._run(self._job(on_conflict="replace"))
        self.provider.tree["/"].append(
            RemoteEntry(id="/new.txt", name="new.txt", is_dir=False, etag="n1")
        )
        self.provider.tree["/"][1] = RemoteEntry(
            id="/readme.txt", name="readme.txt", is_dir=False, etag="e1-changed"
        )
        job = self._job(on_conflict="replace")
        self._run(job)
        self.assertEqual(job.stats["files"]["files"], 1)
        self.assertEqual(job.stats["files"]["updated"], 1)
        self.assertEqual(job.stats["files"]["unchanged"], 2)
        self.assertEqual(job.stats["files"]["total_files"], 4)
        self.assertEqual(
            sorted(self.provider.last_source.opened), ["/new.txt", "/readme.txt"]
        )

    def test_a_job_with_other_options_does_not_inherit_the_done_list(self):
        self._run(self._job())
        other = tree.create_folder(self.user, "Elsewhere")
        job = self._job(destination=str(other.uuid), create_root_folder=False)
        self._run(job)
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertEqual(
            File.objects.filter(parent=other, node_type=File.NodeType.FILE).count(), 1
        )

    def test_a_locally_deleted_file_is_imported_again(self):
        self._run(self._job())
        gone = File.objects.get(owner=self.user, name="report.pdf")
        trash.soft_delete(gone)
        job = self._job()
        self._run(job)
        self.assertEqual(job.stats["files"]["files"], 1)
        self.assertEqual(self.provider.last_source.opened, ["/Docs/report.pdf"])

    def test_entries_without_any_version_marker_are_always_fetched(self):
        self.provider.tree["/"] = [
            RemoteEntry(id="/blank.txt", name="blank.txt", is_dir=False)
        ]
        self._run(self._job(on_conflict="replace"))
        job = self._job(on_conflict="replace")
        self._run(job)
        self.assertEqual(job.stats["files"]["updated"], 1)
        self.assertEqual(self.provider.last_source.opened, ["/blank.txt"])

    def test_size_and_mtime_stand_in_for_a_missing_etag(self):
        entry = RemoteEntry(id="/x", name="x", is_dir=False, size=3, modified_at=MTIME)
        self.assertEqual(entry.fingerprint, f"3:{MTIME.timestamp():.0f}")
        self.assertEqual(
            RemoteEntry(id="/x", name="x", is_dir=False, etag="e").fingerprint, "e"
        )
        self.assertEqual(RemoteEntry(id="/x", name="x", is_dir=False).fingerprint, "")

    def test_quota_is_checked_before_any_write(self):
        with override_settings(STORAGE_QUOTA_BYTES=10):
            with self.assertRaisesRegex(JobFailed, "Not enough space"):
                self._run(self._job())
        self.assertFalse(File.objects.filter(owner=self.user).exists())

    def test_quota_check_ignores_what_is_already_imported(self):
        self._run(self._job())
        self.provider.tree["/"].append(
            RemoteEntry(id="/tiny.txt", name="tiny.txt", is_dir=False, size=1, etag="t")
        )
        used = quota.personal_usage(self.user)
        with override_settings(STORAGE_QUOTA_BYTES=used + 100):
            job = self._job()
            self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["files"], 1)

    def test_a_quota_refusal_mid_copy_fails_the_job(self):
        """One refused write means every later entry would fail identically."""
        from workspace.files.services.quota import QuotaExceeded

        with patch(
            "workspace.files.services.tree.create_file",
            side_effect=QuotaExceeded("Your personal storage is full."),
        ):
            with self.assertRaisesRegex(JobFailed, "full"):
                self._run(self._job())
        self.assertFalse(
            ImportJobItem.objects.filter(status=ImportJobItem.Status.FAILED).exists(),
            "a quota refusal stops the job, it does not fail entries one by one",
        )

    def test_listing_failure_during_planning_fails_the_job(self):
        self.provider.fail_list.add("/Docs")
        with self.assertRaisesRegex(JobFailed, "Could not list '/Docs'"):
            self._run(self._job())

    def test_a_vanished_file_is_recorded_and_the_import_goes_on(self):
        self.provider.fail_open.add("/Docs/report.pdf")
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        item = ImportJobItem.objects.get(job=job, remote_id="/Docs/report.pdf")
        self.assertEqual(item.status, ImportJobItem.Status.FAILED)
        self.assertIn("vanished", item.error)
        self.assertEqual(job.stats["files"]["failed"], 1)
        self.assertEqual(job.stats["files"]["files"], 2)

    @override_settings(IMPORTS_MAX_CONSECUTIVE_ERRORS=2)
    def test_too_many_consecutive_errors_fail_the_job(self):
        self.provider.fail_open.update(
            {"/readme.txt", "/Docs/report.pdf", "/Docs/Archive/old.txt"}
        )
        with self.assertRaisesRegex(JobFailed, "consecutive errors"):
            self._run(self._job())

    def test_cancellation_stops_between_files_and_keeps_what_was_done(self):
        job = self._job()
        original = ImportContext.cancelled

        def cancel_after_first_file(ctx):
            return bool(ctx.stats.get("files"))

        with patch.object(ImportContext, "cancelled", cancel_after_first_file):
            self.assertIs(self._run(job), Outcome.CANCELLED)
        self.assertEqual(job.stats["files"]["files"], 1)
        self.assertEqual(
            set(
                ImportJobItem.objects.filter(job=job).values_list(
                    "remote_id", flat=True
                )
            ),
            # The one file that made it, plus the folders walked on the way.
            {"/readme.txt", "/Docs"},
        )
        self.assertIs(original, ImportContext.cancelled)

    def test_deadline_pauses_and_a_later_slice_resumes_without_duplicates(self):
        job = self._job()
        self.assertIs(
            self._run(job, deadline=timezone.now() - timedelta(seconds=1)),
            Outcome.PAUSED,
        )
        self.assertEqual(job.stats["files"]["phase"], "listing")

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertEqual(File.objects.filter(owner=self.user).count(), 6)
        # and running it once more is a no-op
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(File.objects.filter(owner=self.user).count(), 6)

    def test_names_the_files_module_refuses_are_recorded_per_entry(self):
        self.provider.tree["/"] = [
            RemoteEntry(id="/a%2Fb", name="a/b.txt", is_dir=False, etag="1"),
            RemoteEntry(id="/long", name="x" * 300 + ".txt", is_dir=False, etag="2"),
            RemoteEntry(
                id="/mime",
                name="weird.bin",
                is_dir=False,
                etag="3",
                mime_type="application/" + "x" * 200,
            ),
        ]
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        names = sorted(
            f.name
            for f in File.objects.filter(owner=self.user, node_type=File.NodeType.FILE)
        )
        self.assertEqual(names, ["a-b.txt", "weird.bin", "x" * 255])
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertLessEqual(len(File.objects.get(name="weird.bin").mime_type), 100)

    def test_storage_layer_errors_are_recorded_per_entry_and_the_job_goes_on(self):
        job = self._job()
        with patch(
            "workspace.files.services.tree.create_file",
            side_effect=ValueError("bad name"),
        ):
            self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["failed"], 3)
        self.assertEqual(
            ImportJobItem.objects.filter(
                job=job, status=ImportJobItem.Status.FAILED
            ).count(),
            3,
        )
        self.assertIn(
            "not accepted",
            ImportJobItem.objects.filter(job=job, status=ImportJobItem.Status.FAILED)
            .first()
            .error,
        )

    def test_root_folder_name_is_sanitised(self):
        # As long as the column takes: the " import" suffix carries the
        # folder name past 255 characters.
        self.conn.name = "Nextcloud/Home " + "x" * 240
        self.conn.save()
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        root = File.objects.get(uuid=job.stats["files"]["root_folder"])
        self.assertNotIn("/", root.name)
        self.assertLessEqual(len(root.name), 255)
        self.assertTrue(root.name.startswith("Nextcloud-Home"))

    def test_replaced_file_keeps_a_fresh_modification_stamp(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        mine = tree.create_file(
            self.user, "readme.txt", root, content=ContentFile(b"mine")
        )
        before = mine.updated_at
        self._run(self._job(on_conflict="replace"))
        mine.refresh_from_db()
        self.assertGreater(mine.updated_at, before)
        self.assertNotEqual(mine.updated_at, MTIME)

    def test_folders_differing_only_in_case_are_merged(self):
        # Local folder names are unique case-insensitively, because the two
        # would be one directory on a case-insensitive filesystem.
        self.provider.tree["/"] = [
            RemoteEntry(id="/Docs", name="Docs", is_dir=True),
            RemoteEntry(id="/docs", name="docs", is_dir=True),
        ]
        self.provider.tree["/docs"] = [
            RemoteEntry(id="/docs/x.txt", name="x.txt", is_dir=False, etag="x")
        ]
        self._run(self._job())
        root = File.objects.get(owner=self.user, name="Nextcloud import")
        names = sorted(
            File.objects.filter(
                parent=root, node_type=File.NodeType.FOLDER
            ).values_list("name", flat=True)
        )
        self.assertEqual(names, ["Docs"])
        self.assertTrue(File.objects.filter(parent__name="Docs", name="x.txt").exists())

    def test_listing_phase_resumes_from_its_persisted_stack(self):
        job = self._job()
        calls = {"n": 0}
        original = ImportContext.out_of_time

        def out_of_time_after_two_listings(ctx):
            return calls["n"] >= 2

        def counting_list(source_self, entry_id):
            calls["n"] += 1
            yield from self.provider.tree.get(entry_id, [])

        from workspace.imports.tests.fakes import FakeFileSource

        with (
            patch.object(FakeFileSource, "list_dir", counting_list),
            patch.object(ImportContext, "out_of_time", out_of_time_after_two_listings),
        ):
            self.assertIs(self._run(job), Outcome.PAUSED)
        self.assertIn("plan_stack", job.stats["files"])
        self.assertEqual(
            job.stats["files"]["total_files"], 2
        )  # / and /Docs listed, /Docs/Archive pending
        self.assertIs(original, ImportContext.out_of_time)

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["total_files"], 3)
        self.assertEqual(job.stats["files"]["files"], 3)

    def test_missing_destination_fails_the_job(self):
        job = self._job(
            destination="00000000-0000-0000-0000-000000000000", create_root_folder=False
        )
        with self.assertRaisesRegex(JobFailed, "destination folder no longer exists"):
            self._run(job)


class GroupDestinationTests(IsolatedMediaRootMixin, ImporterTestCase):
    """A shared folder imported straight into a group folder. Moves land on
    group paths other tests write too, hence a media root of its own."""

    def setUp(self):
        super().setUp()
        self.team = Group.objects.create(name="Team")
        self.user.groups.add(self.team)
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.bob.groups.add(self.team)
        self.team_root = tree.create_folder(self.bob, "Team", group=self.team)

    def _group_paths(self):
        return {
            self._path(f)
            for f in File.objects.filter(group=self.team, deleted_at__isnull=True)
        }

    def test_the_files_land_in_the_group_folder(self):
        job = self._job(destination=str(self.team_root.uuid))
        self.assertIs(self._run(job), Outcome.DONE)

        self.assertEqual(
            self._group_paths(),
            {
                "Team",
                "Team/Nextcloud import",
                "Team/Nextcloud import/readme.txt",
                "Team/Nextcloud import/Docs",
                "Team/Nextcloud import/Docs/report.pdf",
                "Team/Nextcloud import/Docs/Archive",
                "Team/Nextcloud import/Docs/Archive/old.txt",
            },
        )
        self.assertFalse(
            File.objects.filter(owner=self.user, group__isnull=True).exists()
        )
        self.assertEqual(job.stats["files"]["files"], 3)

    def test_the_copy_is_charged_to_the_group(self):
        self._run(self._job(destination=str(self.team_root.uuid)))
        self.assertGreater(quota.group_usage(self.team), 0)
        self.assertEqual(quota.personal_usage(self.user), 0)

    def test_the_plan_checks_the_group_quota(self):
        GroupStorageQuota.objects.create(group=self.team, quota_bytes=10)
        with self.assertRaisesRegex(JobFailed, "Not enough space"):
            self._run(self._job(destination=str(self.team_root.uuid)))
        self.assertEqual(self._group_paths(), {"Team"})

    def test_a_full_personal_bucket_does_not_hold_up_a_group_import(self):
        with override_settings(STORAGE_QUOTA_BYTES=0):
            job = self._job(destination=str(self.team_root.uuid))
            self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["files"], 3)

    def test_a_folder_another_member_made_is_reused(self):
        theirs = tree.create_folder(self.bob, "Nextcloud import", self.team_root)
        self._run(self._job(destination=str(self.team_root.uuid)))
        self.assertEqual(
            File.objects.filter(
                parent=self.team_root, node_type=File.NodeType.FOLDER
            ).get(),
            theirs,
        )
        self.assertTrue(File.objects.filter(parent=theirs, name="readme.txt").exists())

    def test_a_second_run_recognises_what_the_first_imported(self):
        options = {"destination": str(self.team_root.uuid)}
        self._run(self._job(**options))
        before = self._group_paths()

        job = self._job(**options)
        self.assertIs(self._run(job), Outcome.DONE)

        self.assertEqual(self._group_paths(), before)
        self.assertEqual(job.stats["files"]["unchanged"], 3)
        self.assertEqual(job.stats["files"].get("files", 0), 0)

    def test_leaving_the_group_stops_the_job_at_the_next_slice(self):
        job = self._job(destination=str(self.team_root.uuid))
        original = ImportContext.should_stop

        def pause_after_the_first_file(ctx_self):
            if File.objects.filter(
                group=self.team, node_type=File.NodeType.FILE
            ).exists():
                return Outcome.PAUSED
            return original(ctx_self)

        with patch.object(ImportContext, "should_stop", pause_after_the_first_file):
            self.assertIs(self._run(job), Outcome.PAUSED)
        written = self._group_paths()

        self.user.groups.remove(self.team)
        self.provider.last_source = None
        with self.assertRaisesMessage(JobFailed, "no longer a member"):
            self._run(job)
        self.assertEqual(self._group_paths(), written)
        self.assertIsNone(self.provider.last_source, "the remote is not contacted")

    def test_a_root_folder_moved_into_a_group_left_since_stops_the_job(self):
        """A personal import whose folder the user moved into a group folder
        writes into that group from then on: leaving the group stops it."""
        job = self._job()
        original = ImportContext.should_stop

        def pause_once_the_root_exists(ctx_self):
            if ctx_self.stats.get("root_folder"):
                return Outcome.PAUSED
            return original(ctx_self)

        with patch.object(ImportContext, "should_stop", pause_once_the_root_exists):
            self.assertIs(self._run(job), Outcome.PAUSED)
        root = File.objects.get(uuid=job.stats["files"]["root_folder"])
        tree.move(root, self.team_root, acting_user=self.user)

        self.user.groups.remove(self.team)
        self.provider.last_source = None
        with self.assertRaisesMessage(JobFailed, "no longer a member"):
            self._run(job)
        self.assertIsNone(self.provider.last_source, "the remote is not contacted")

    def test_a_personal_root_folder_is_not_a_group_root_of_the_same_name(self):
        """At the root of the owner's files, a group's root folder with the
        import's name is in another tree: the import makes its own."""
        named_like_it = Group.objects.create(name="Nextcloud import")
        self.user.groups.add(named_like_it)
        group_root = tree.create_folder(
            self.bob, "Nextcloud import", group=named_like_it
        )

        self._run(self._job())

        root = File.objects.get(
            owner=self.user, group__isnull=True, name="Nextcloud import"
        )
        self.assertNotEqual(root, group_root)
        self.assertFalse(File.objects.filter(parent=group_root).exists())


PIPELINE = subscriber_name(run_pipeline_on_event)
INDEX = subscriber_name(index_on_event)


class FollowUpPriorityTests(ImporterTestCase):
    """An import must not hold up the processing of the files people upload."""

    def _files_tasks(self, job, run=()):
        with (
            queued_tasks(run=run, label=by_subscriber) as sent,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertIs(self._run(job), Outcome.DONE)
        return [
            task for task in sent if task[0].startswith(("files.", "workspace.files."))
        ]

    def test_imported_files_and_folders_are_followed_at_low_priority(self):
        sent = self._files_tasks(self._job())

        # Three files and three folders, each handed to the pipeline (which
        # runs nothing on a folder) and to the search index.
        self.assertCountEqual(
            sent, [(PIPELINE, LOW_PRIORITY)] * 6 + [(INDEX, LOW_PRIORITY)] * 6
        )

    def test_a_replaced_file_is_followed_at_low_priority(self):
        root = tree.create_folder(self.user, "Nextcloud import")
        tree.create_file(self.user, "readme.txt", root, content=ContentFile(b"mine"))

        sent = self._files_tasks(self._job(on_conflict="replace"))

        self.assertCountEqual(
            sent, [(PIPELINE, LOW_PRIORITY)] * 5 + [(INDEX, LOW_PRIORITY)] * 5
        )

    def test_an_import_announces_every_file_and_folder_it_makes(self):
        """Like any other write: a reader of the stream is never handed a
        file changed or trashed that it was not told existed."""
        # Held: the pipeline that follows a file announces events of its own.
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            self.assertIs(self._run(self._job()), Outcome.DONE)

        entries, _position = read_user_events("files", self.user.pk)
        made = [
            event for _at, event in entries if event["type"] == "files.file.created"
        ]
        self.assertEqual(
            {event["subject"] for event in made},
            {str(pk) for pk in File.objects.values_list("pk", flat=True)},
        )
        self.assertEqual(len(made), 6)

    def test_an_imported_file_is_still_processed_and_indexed(self):
        self._files_tasks(self._job(), run={PIPELINE, INDEX})

        readme = self._files()["readme.txt"]
        self.assertEqual(readme.processing_status, File.ProcessingStatus.READY)
        if connection.vendor == "sqlite" and fts5_available():
            self.assertTrue(SearchIndexState.objects.filter(file=readme).exists())


class CopyPhaseListingFailureTests(ImporterTestCase):
    def test_unlistable_folder_is_recorded_and_the_rest_continues(self):
        job = self._job()
        job.stats = {"files": {"planned": True}}  # skip the listing phase
        self.provider.fail_list.add("/Docs/Archive")
        self.assertIs(self._run(job), Outcome.DONE)
        item = ImportJobItem.objects.get(job=job, remote_id="/Docs/Archive")
        self.assertEqual(item.status, ImportJobItem.Status.FAILED)
        self.assertIn("cannot list", item.error)
        self.assertEqual(job.stats["files"]["files"], 2)
        self.assertEqual(job.stats["files"]["failed"], 1)


class NoMarkerResumeTests(ImporterTestCase):
    def test_entries_without_marker_are_not_copied_twice_after_a_pause(self):
        self.provider.tree["/"] = [
            RemoteEntry(id="/a.txt", name="a.txt", is_dir=False),
            RemoteEntry(id="/b.txt", name="b.txt", is_dir=False),
        ]
        job = self._job()
        job.stats = {"files": {"planned": True}}

        def out_of_time_after_first_file(ctx):
            return bool(ctx.stats.get("files"))

        with patch.object(ImportContext, "out_of_time", out_of_time_after_first_file):
            self.assertIs(self._run(job), Outcome.PAUSED)
        self.assertIs(self._run(job), Outcome.DONE)
        names = sorted(
            File.objects.filter(
                owner=self.user, node_type=File.NodeType.FILE
            ).values_list("name", flat=True)
        )
        self.assertEqual(names, ["a.txt", "b.txt"])

    def test_dot_names_and_backslashes_are_made_safe(self):
        from workspace.imports.importers.files import safe_local_name

        self.assertEqual(safe_local_name("."), "untitled")
        self.assertEqual(safe_local_name(".."), "untitled")
        self.assertEqual(safe_local_name(" .. "), "untitled")
        self.assertEqual(safe_local_name("a\\b"), "a-b")
        self.assertEqual(safe_local_name("x" * 300), "x" * 255)


class SliceCutShortTests(ImporterTestCase):
    def test_a_listing_cut_short_leaves_no_partial_counts(self):
        """A soft time limit in the middle of a directory must not persist
        half of that directory's counts: the directory is relisted next time
        and the counts would be added twice."""
        from celery.exceptions import SoftTimeLimitExceeded

        from workspace.imports.tests.fakes import FakeFileSource

        job = self._job()

        def cut_list(source_self, entry_id):
            entries = self.provider.tree.get(entry_id, [])
            yield from entries[:2]  # "/" yields its folder and its file
            raise SoftTimeLimitExceeded()

        with patch.object(FakeFileSource, "list_dir", cut_list):
            with self.assertRaises(SoftTimeLimitExceeded):
                self._run(job)
        self.assertEqual(job.stats["files"]["total_files"], 0)
        self.assertEqual(job.stats["files"]["total_bytes"], 0)

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["total_files"], 3)

    def test_an_entry_cut_short_twice_is_given_up(self):
        """The in-flight marker survives a slice the soft limit ended; on the
        third attempt the entry is reported failed instead of fetched again,
        so a file too big for one slice cannot loop forever."""
        job = self._job()
        job.stats = {
            "files": {
                "in_flight": {"id": "/readme.txt", "fingerprint": "e1", "attempts": 2}
            }
        }
        job.save()

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertNotIn("/readme.txt", self.provider.last_source.opened)
        item = ImportJobItem.objects.get(job=job, remote_id="/readme.txt")
        self.assertEqual(item.status, ImportJobItem.Status.FAILED)
        self.assertIn("Gave up after 2 attempts", item.error)
        self.assertEqual(job.stats["files"]["failed"], 1)
        self.assertEqual(job.stats["files"]["files"], 2)
        self.assertNotIn("in_flight", job.stats["files"])

    def test_in_flight_marker_is_dropped_once_the_entry_is_handled(self):
        job = self._job()
        self.provider.fail_open.add("/Docs/report.pdf")
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertNotIn("in_flight", job.stats["files"])

    def test_in_flight_marker_is_persisted_for_files_that_spool_to_disk(self):
        from workspace.imports.importers import files as files_importer

        job = self._job()
        seen = []
        original = ImportContext.save_stats

        def spy(ctx):
            seen.append(dict(ctx.stats.get("in_flight") or {}))
            original(ctx)

        with (
            patch.object(files_importer, "_SPOOL_MAX_MEMORY", 5),
            patch.object(ImportContext, "save_stats", spy),
        ):
            self.assertIs(self._run(job), Outcome.DONE)
        ids = [m.get("id") for m in seen if m]
        self.assertIn("/readme.txt", ids)  # size 9
        self.assertIn("/Docs/report.pdf", ids)  # size 5
        self.assertNotIn("/Docs/Archive/old.txt", ids)  # size 3

    def test_a_new_remote_version_resets_the_attempt_count(self):
        job = self._job()
        job.stats = {
            "files": {
                "in_flight": {"id": "/readme.txt", "fingerprint": "old", "attempts": 2}
            }
        }
        job.save()

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertIn("/readme.txt", self.provider.last_source.opened)
        self.assertEqual(
            ImportJobItem.objects.get(job=job, remote_id="/readme.txt").status,
            ImportJobItem.Status.DONE,
        )
        self.assertNotIn("failed", job.stats["files"])

    def test_the_file_and_its_done_record_commit_together(self):
        """A crash between the write and the record must not leave a file the
        next slice cannot recognise (it would be imported a second time)."""
        job = self._job()
        original = ImportContext.report_item

        def crash_on_done(ctx, remote_id, status, **kwargs):
            if status == ImportJobItem.Status.DONE:
                raise RuntimeError("worker died")
            return original(ctx, remote_id, status, **kwargs)

        with patch.object(ImportContext, "report_item", crash_on_done):
            with self.assertRaises(RuntimeError):
                self._run(job)
        self.assertFalse(
            File.objects.filter(owner=self.user, node_type=File.NodeType.FILE).exists()
        )
        self.assertFalse(ImportJobItem.objects.filter(job=job).exists())


class MetadataPhaseTests(ImporterTestCase):
    """The follow-up phase that brings over favorites and tags once the files
    are copied."""

    def _imported(self):
        files = self._files()
        return files

    def test_a_provider_without_metadata_leaves_the_phase_a_no_op(self):
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertIsNone(self.provider.last_metadata)
        self.assertEqual(job.stats["files"]["phase"], "done")
        self.assertFalse(FileFavorite.objects.exists())

    def test_favorites_land_on_the_imported_files_and_folders(self):
        self.provider.favorites = ["/readme.txt", "/Docs"]
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)

        files = self._files()
        self.assertEqual(
            set(
                FileFavorite.objects.filter(owner=self.user).values_list(
                    "file__name", flat=True
                )
            ),
            {"readme.txt", "Docs"},
        )
        self.assertEqual(job.stats["files"]["favorites"], 2)
        self.assertTrue(self.provider.last_metadata.closed)
        self.assertIn(files["Docs"].uuid, {f.uuid for f in files.values()})

    def test_a_favorite_on_something_never_imported_is_ignored(self):
        self.provider.favorites = ["/readme.txt", "/elsewhere/other.txt"]
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(FileFavorite.objects.count(), 1)

    def test_a_favorite_whose_local_file_is_gone_is_ignored(self):
        self.provider.favorites = ["/readme.txt"]
        self.assertIs(self._run(self._job()), Outcome.DONE)
        trash.soft_delete(self._files()["readme.txt"], acting_user=self.user)
        FileFavorite.objects.all().delete()
        # Gone from the remote too, so the second run has nothing to re-import
        # and only the stale mapping is left to match against.
        self.provider.tree["/"] = [
            e for e in self.provider.tree["/"] if e.id != "/readme.txt"
        ]

        self.assertIs(self._run(self._job()), Outcome.DONE)
        self.assertFalse(FileFavorite.objects.exists())

    def test_a_favorite_follows_a_file_imported_again_after_a_local_delete(self):
        self.provider.favorites = ["/readme.txt"]
        self.assertIs(self._run(self._job()), Outcome.DONE)
        trash.soft_delete(self._files()["readme.txt"], acting_user=self.user)
        FileFavorite.objects.all().delete()

        self.assertIs(self._run(self._job()), Outcome.DONE)
        self.assertEqual(
            FileFavorite.objects.get(owner=self.user).file, self._files()["readme.txt"]
        )

    def test_tags_are_created_once_and_attached(self):
        self.provider.tags = [
            ("4", "Invoices", ["/readme.txt", "/Docs/report.pdf"]),
            ("9", "Photos", ["/Docs/report.pdf"]),
        ]
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)

        self.assertEqual(
            set(Tag.objects.filter(owner=self.user).values_list("name", flat=True)),
            {"Invoices", "Photos"},
        )
        report = self._files()["report.pdf"]
        self.assertEqual(
            set(
                FileTag.objects.filter(file=report).values_list("tag__name", flat=True)
            ),
            {"Invoices", "Photos"},
        )
        self.assertEqual(job.stats["files"]["tags"], 3)
        self.assertEqual(self.provider.last_metadata.tagged_calls, ["4", "9"])

    def test_running_the_import_again_duplicates_nothing(self):
        self.provider.favorites = ["/readme.txt"]
        self.provider.tags = [("4", "Invoices", ["/readme.txt"])]
        self.assertIs(self._run(self._job()), Outcome.DONE)

        second = self._job()
        self.assertIs(self._run(second), Outcome.DONE)
        self.assertEqual(FileFavorite.objects.count(), 1)
        self.assertEqual(FileTag.objects.count(), 1)
        self.assertEqual(Tag.objects.count(), 1)
        self.assertNotIn("favorites", second.stats["files"])
        self.assertNotIn("tags", second.stats["files"])

    def test_a_remote_that_cannot_answer_does_not_fail_the_import(self):
        self.provider.favorites = ["/readme.txt"]
        self.provider.fail_metadata = "favorites"
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["phase"], "done")
        self.assertIn("cannot read favorites", job.stats["files"]["metadata_error"])
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertTrue(self.provider.last_metadata.closed)
        # Said in the summary the finished-import notification carries.
        summary = FilesImporter().summarize(job.stats["files"])
        self.assertIn("3 files", summary)
        self.assertIn("favorites and tags not imported", summary)
        self.assertIn("cannot read favorites", summary)

    def test_a_tag_that_cannot_be_read_does_not_fail_the_import(self):
        self.provider.tags = [
            ("4", "Invoices", ["/readme.txt"]),
            ("9", "Photos", ["/readme.txt"]),
        ]
        self.provider.fail_metadata = "tagged:9"
        job = self._job()
        self.assertIs(self._run(job), Outcome.DONE)
        self.assertIn("cannot read tag 9", job.stats["files"]["metadata_error"])
        # The tags read before the failure are kept.
        self.assertEqual(FileTag.objects.count(), 1)

    def test_the_phase_resumes_where_the_slice_stopped(self):
        self.provider.favorites = ["/readme.txt"]
        self.provider.tags = [
            ("4", "Invoices", ["/readme.txt"]),
            ("9", "Photos", ["/Docs/report.pdf"]),
        ]
        job = self._job()
        # Out of time as soon as the copy is over: favorites are applied, then
        # the tag loop stops on its first check.
        with patch.object(
            ImportContext,
            "out_of_time",
            lambda ctx: ctx.stats.get("favorites_read", False),
        ):
            self.assertIs(self._run(job), Outcome.PAUSED)
        self.assertEqual(job.stats["files"]["phase"], "metadata")
        self.assertEqual(job.stats["files"]["favorites"], 1)
        self.assertEqual(len(job.stats["files"]["tag_stack"]), 2)
        self.assertFalse(FileTag.objects.exists())

        self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(job.stats["files"]["phase"], "done")
        self.assertNotIn("tag_stack", job.stats["files"])
        self.assertEqual(FileTag.objects.count(), 2)
        # Favorites are read once, not again on the slice that resumes.
        self.assertEqual(job.stats["files"]["favorites"], 1)
        self.assertEqual(FileFavorite.objects.count(), 1)

    def test_a_cancelled_slice_stops_the_phase(self):
        self.provider.tags = [("4", "Invoices", ["/readme.txt"])]
        job = self._job()
        with patch.object(
            ImportContext,
            "cancelled",
            lambda ctx: ctx.stats.get("favorites_read", False),
        ):
            self.assertIs(self._run(job), Outcome.CANCELLED)
        self.assertFalse(FileTag.objects.exists())

    def test_favorites_of_an_earlier_import_on_the_same_connection_are_matched(self):
        first = self._job()
        self.assertIs(self._run(first), Outcome.DONE)

        # A second job that copies nothing new still applies what the remote
        # says about the files the first one brought over.
        self.provider.favorites = ["/readme.txt"]
        second = self._job()
        self.assertIs(self._run(second), Outcome.DONE)
        self.assertEqual(
            FileFavorite.objects.get(owner=self.user).file.name, "readme.txt"
        )

    def test_a_slice_that_pauses_in_the_metadata_phase_does_not_re_walk_the_tree(self):
        self.provider.tags = [("4", "Invoices", ["/readme.txt"])]
        job = self._job()
        with patch.object(
            ImportContext,
            "out_of_time",
            lambda ctx: ctx.stats.get("favorites_read", False),
        ):
            self.assertIs(self._run(job), Outcome.PAUSED)
        self.assertTrue(job.stats["files"]["copied"])

        listed = []
        original = FakeFileSource.list_dir
        with patch.object(
            FakeFileSource,
            "list_dir",
            lambda src, entry_id: (listed.append(entry_id), original(src, entry_id))[1],
        ):
            self.assertIs(self._run(job), Outcome.DONE)
        self.assertEqual(listed, [])


class TargetsBeyondTheParameterLimitTests(ImporterTestCase):
    """More imported entries than SQLite binds in one statement, the limit
    lowered so a hundred ids stand in for the 32766 it takes in production."""

    PARAMETER_LIMIT = 40

    def test_live_targets_among_more_ids_than_a_statement_binds(self):
        kept = tree.create_file(self.user, "kept.txt")
        trashed = tree.create_file(self.user, "trashed.txt")
        trash.soft_delete(trashed, acting_user=self.user)
        asked = [uuid.uuid4() for _ in range(self.PARAMETER_LIMIT * 2)]
        asked += [kept.uuid, trashed.uuid]

        with sqlite_parameter_limit(self.PARAMETER_LIMIT):
            alive = self.importer.live_targets(self.user, asked)

        self.assertEqual(alive, {kept.uuid})

    def test_imported_targets_among_more_remote_ids_than_a_statement_binds(self):
        kept = tree.create_file(self.user, "kept.txt")
        job = ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.COMPLETED
        )
        ImportJobItem.objects.create(
            job=job,
            kind="files",
            remote_id="/kept.txt",
            status=ImportJobItem.Status.DONE,
            target_uuid=kept.uuid,
        )
        ctx = ImportContext(job, self.provider, self.importer)
        remote_ids = [f"/absent-{i}.txt" for i in range(self.PARAMETER_LIMIT * 2)]
        remote_ids.append("/kept.txt")

        with sqlite_parameter_limit(self.PARAMETER_LIMIT):
            targets = self.importer._imported_targets(ctx, remote_ids)

        self.assertEqual(targets, {"/kept.txt": kept.uuid})
