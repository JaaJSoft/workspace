from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.common.url_guard import UnsafeUrl
from workspace.core.tests.streams import OpenStream
from workspace.files.models import File
from workspace.files.services import tree
from workspace.imports.importers.base import Outcome
from workspace.imports.models import ImportConnection, ImportJob, ImportJobItem
from workspace.imports.providers.base import RemoteCard
from workspace.imports.services import jobs as svc
from workspace.imports.sse_provider import SLUG
from workspace.imports.tasks import purge_old_jobs, recover_stale_jobs, run_import_job
from workspace.notifications.models import Notification
from workspace.people.models import Person

from .fakes import FakeFileSource, fake_provider

User = get_user_model()


@override_settings(IMPORTS_ALLOWED_HOSTS=["x", "y"])
class JobsTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.provider = fake_provider()
        self.conn = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Cloud",
            base_url="https://x/dav",
            username="a",
        )
        cache.clear()

    def tearDown(self):
        cache.clear()


class CreateJobTests(JobsTestCase):
    def test_creates_a_pending_job_with_validated_options_and_enqueues_it(self):
        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                job = svc.create_job(
                    self.user, self.conn, ["files"], {"files": {"source_path": "Docs/"}}
                )
        enqueue.assert_called_once_with(job)
        self.assertEqual(job.status, ImportJob.Status.PENDING)
        self.assertEqual(job.kinds, ["files"])
        self.assertEqual(
            job.options["files"],
            {
                "source_path": "/Docs",
                "destination": None,
                "on_conflict": "rename",
                "create_root_folder": True,
            },
        )

    def test_rejects_empty_unknown_and_unsupported_kinds(self):
        with self.assertRaises(svc.InvalidKinds):
            svc.create_job(self.user, self.conn, [])
        with self.assertRaisesRegex(
            svc.InvalidKinds, "This server cannot import photos"
        ):
            svc.create_job(self.user, self.conn, ["photos"])
        self.provider.kinds = frozenset({"files", "calendar"})
        try:
            with self.assertRaisesRegex(
                svc.InvalidKinds, "This server cannot import calendar"
            ):
                svc.create_job(self.user, self.conn, ["calendar"])
        finally:
            self.provider.kinds = frozenset({"files"})

    def test_rejects_invalid_options_per_kind(self):
        with self.assertRaises(svc.InvalidJobOptions) as caught:
            svc.create_job(
                self.user, self.conn, ["files"], {"files": {"on_conflict": "explode"}}
            )
        self.assertIn("on_conflict", caught.exception.errors["files"])

    def test_source_path_refuses_dot_segments(self):
        with self.assertRaises(svc.InvalidJobOptions) as caught:
            svc.create_job(
                self.user, self.conn, ["files"], {"files": {"source_path": "/a/../b"}}
            )
        self.assertIn("source_path", caught.exception.errors["files"])

    def test_destination_must_be_the_users_folder(self):
        other = User.objects.create_user(username="bob", password="pw")
        theirs = File.objects.create(
            owner=other, name="x", node_type=File.NodeType.FOLDER
        )
        with self.assertRaises(svc.InvalidJobOptions):
            svc.create_job(
                self.user,
                self.conn,
                ["files"],
                {"files": {"destination": str(theirs.uuid)}},
            )

    def test_destination_may_be_a_group_folder_the_user_can_add_to(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        folder = tree.create_folder(self.user, "Team", group=team)
        with patch("workspace.imports.services.jobs._enqueue"):
            job = svc.create_job(
                self.user,
                self.conn,
                ["files"],
                {"files": {"destination": str(folder.uuid)}},
            )
        self.assertEqual(job.options["files"]["destination"], str(folder.uuid))

    def test_a_group_folder_out_of_reach_is_refused_like_a_missing_one(self):
        other = Group.objects.create(name="Other")
        theirs = tree.create_folder(self.user, "Other", group=other)

        def refusal(destination):
            with self.assertRaises(svc.InvalidJobOptions) as caught:
                svc.create_job(
                    self.user,
                    self.conn,
                    ["files"],
                    {"files": {"destination": destination}},
                )
            return caught.exception.errors

        self.assertEqual(
            refusal(str(theirs.uuid)), refusal("00000000-0000-0000-0000-000000000000")
        )

    def test_one_running_job_per_connection(self):
        ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.RUNNING
        )
        with self.assertRaises(svc.JobAlreadyRunning):
            svc.create_job(self.user, self.conn, ["files"])

    def test_the_guard_is_a_database_constraint_not_a_lookup(self):
        ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.PENDING
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ImportJob.objects.create(
                connection=self.conn, kinds=["files"], status=ImportJob.Status.RUNNING
            )
        ImportJob.objects.filter(connection=self.conn).update(
            status=ImportJob.Status.FAILED
        )
        ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.RUNNING
        )


class RunJobTests(JobsTestCase):
    def _pending(self):
        return ImportJob.objects.create(
            connection=self.conn, kinds=["files"], options={"files": {}}
        )

    def test_runs_to_completion_and_notifies(self):
        job = self._pending()
        self.assertIs(svc.run_job(job.pk), Outcome.DONE)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)
        self.assertIsNotNone(job.started_at)
        self.assertIsNotNone(job.finished_at)
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertEqual(job.stats["files"]["phase"], "done")

        notif = Notification.objects.get(recipient=self.user)
        self.assertEqual(notif.origin, "imports")
        self.assertIn("finished", notif.title)
        self.assertIn("3 files", notif.body)
        self.assertEqual(notif.url, f"/imports?job={job.pk}")

    def test_progress_events_reach_the_owner_mailbox(self):
        job = self._pending()
        # The stream is open before the job runs, as a page watching it would be.
        stream = OpenStream(self.user, SLUG)
        stream.open()
        with self.captureOnCommitCallbacks(execute=True):
            svc.run_job(job.pk)
        stream.wake()
        self.assertEqual(
            len(stream.sent), 1
        )  # newest payload supersedes the older ones
        _slug, event, _position = stream.sent[0]
        self.assertEqual(event["type"], "imports.job.progressed")
        self.assertEqual(event["subject"], str(job.pk))
        self.assertEqual(
            event["data"],
            {"uuid": str(job.pk), "status": "completed", "current": "", "error": ""},
        )
        self.assertIsNone(event["actor"])
        self.assertEqual(stream.wake(), [])

    def test_failed_job_records_the_reason(self):
        self.provider.fail_list.add("/")
        job = self._pending()
        self.assertIs(svc.run_job(job.pk), Outcome.FAILED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertIn("Could not list '/'", job.error)
        self.assertIn("failed", Notification.objects.get().title)

    def test_unexpected_exception_fails_the_job_without_propagating(self):
        job = self._pending()
        with patch(
            "workspace.imports.services.jobs._run_slice",
            side_effect=RuntimeError("boom"),
        ):
            self.assertIs(svc.run_job(job.pk), Outcome.FAILED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertIn("Unexpected error", job.error)

    def test_only_pending_or_running_jobs_run(self):
        job = self._pending()
        job.status = ImportJob.Status.COMPLETED
        job.save()
        self.assertIs(svc.run_job(job.pk), Outcome.SKIPPED)
        self.assertIs(
            svc.run_job("00000000-0000-0000-0000-000000000000"), Outcome.SKIPPED
        )

    def test_a_second_worker_is_turned_away_by_the_lock(self):
        job = self._pending()
        with patch("workspace.imports.services.jobs.task_lock") as lock:
            lock.return_value.__enter__.return_value = False
            self.assertIs(svc.run_job(job.pk), Outcome.SKIPPED)

    def test_paused_slice_keeps_the_job_running_and_its_stats(self):
        job = self._pending()
        with override_settings(IMPORTS_BATCH_SECONDS=0):
            self.assertIs(svc.run_job(job.pk), Outcome.PAUSED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.RUNNING)
        self.assertEqual(job.stats["files"]["phase"], "listing")
        self.assertIs(svc.run_job(job.pk), Outcome.DONE)

    def test_a_queued_job_of_a_deactivated_owner_never_runs(self):
        job = self._pending()
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertIs(svc.run_job(job.pk), Outcome.FAILED)

        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertIn("no longer active", job.error)
        self.assertFalse(ImportJobItem.objects.filter(job=job).exists())

    def test_a_resumed_job_stops_once_its_owner_is_deactivated(self):
        job = self._pending()
        with override_settings(IMPORTS_BATCH_SECONDS=0):
            self.assertIs(svc.run_job(job.pk), Outcome.PAUSED)
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        self.assertIs(svc.run_job(job.pk), Outcome.FAILED)

        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertNotEqual(job.stats["files"].get("phase"), "done")

    def test_heartbeat_is_stamped_while_running(self):
        job = self._pending()
        svc.run_job(job.pk)
        job.refresh_from_db()
        self.assertIsNotNone(job.heartbeat_at)

    def test_soft_time_limit_pauses_instead_of_failing(self):
        from celery.exceptions import SoftTimeLimitExceeded

        job = self._pending()
        with patch(
            "workspace.imports.services.jobs._run_slice",
            side_effect=SoftTimeLimitExceeded(),
        ):
            self.assertIs(svc.run_job(job.pk), Outcome.PAUSED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.RUNNING)

    def test_a_transfer_that_never_fits_a_slice_ends_as_failed_entry(self):
        """Before the attempts guard the runner paused and re-enqueued forever:
        every slice restarted the same download and hit the soft limit again."""
        from celery.exceptions import SoftTimeLimitExceeded

        from .fakes import FakeFileSource

        original_open = FakeFileSource.open

        def cut_open(source_self, entry):
            if entry.id == "/b.txt":
                raise SoftTimeLimitExceeded()
            return original_open(source_self, entry)

        job = self._pending()
        with patch.object(FakeFileSource, "open", cut_open):
            self.assertIs(svc.run_job(job.pk), Outcome.PAUSED)
            job.refresh_from_db()
            self.assertEqual(
                job.stats["files"]["in_flight"],
                {"id": "/b.txt", "fingerprint": "", "attempts": 1},
            )
            self.assertIs(svc.run_job(job.pk), Outcome.PAUSED)
            self.assertIs(svc.run_job(job.pk), Outcome.DONE)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)
        self.assertEqual(job.stats["files"]["failed"], 1)
        self.assertEqual(job.stats["files"]["files"], 2)
        self.assertEqual(
            ImportJobItem.objects.get(job=job, remote_id="/b.txt").status,
            ImportJobItem.Status.FAILED,
        )

    def test_a_host_the_guard_refuses_at_run_time_fails_the_job(self):
        """The worker contacts the remote hours after the connection was saved:
        the transport refuses a host that now resolves to a forbidden address,
        and the whole job fails rather than each entry in turn."""
        job = self._pending()
        refused = UnsafeUrl("'x' points to an address this server will not contact.")
        with patch.object(FakeFileSource, "list_dir", side_effect=refused):
            self.assertIs(svc.run_job(job.pk), Outcome.FAILED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertIn("will not contact", job.error)

    def test_cancel_requested_ends_as_cancelled(self):
        job = self._pending()
        ImportJob.objects.filter(pk=job.pk).update(
            status=ImportJob.Status.RUNNING, cancel_requested_at=timezone.now()
        )
        self.assertIs(svc.run_job(job.pk), Outcome.CANCELLED)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.CANCELLED)
        self.assertIn("cancelled", Notification.objects.get().title)

    def test_files_and_contacts_run_in_sequence_off_one_job(self):
        self.provider.cards = {
            "/contacts": [
                RemoteCard(
                    id="/contacts/a.vcf",
                    etag="e1",
                    text="BEGIN:VCARD\r\nVERSION:3.0\r\nUID:a\r\nFN:Ann\r\nEND:VCARD\r\n",
                )
            ]
        }
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files", "contacts"],
            options={
                "files": {},
                "contacts": {"books": [{"remote_id": "/contacts", "group": None}]},
            },
        )
        self.assertIs(svc.run_job(job.pk), Outcome.DONE)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertEqual(job.stats["contacts"]["created"], 1)
        self.assertTrue(
            Person.objects.filter(owner=self.user, display_name="Ann").exists()
        )


class CancelRetryPurgeTests(JobsTestCase):
    def test_cancel_pending_job_ends_it_immediately(self):
        job = ImportJob.objects.create(connection=self.conn, kinds=["files"])
        job = svc.cancel_job(job)
        self.assertEqual(job.status, ImportJob.Status.CANCELLED)
        self.assertIsNotNone(job.finished_at)
        self.assertIs(svc.run_job(job.pk), Outcome.SKIPPED)

    def test_cancel_running_job_only_flags_it(self):
        job = ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.RUNNING
        )
        job = svc.cancel_job(job)
        self.assertEqual(job.status, ImportJob.Status.RUNNING)
        self.assertIsNotNone(job.cancel_requested_at)

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_cancel_running_job_without_a_worker_ends_it_immediately(self):
        """A running job whose heartbeat went stale has lost its worker (killed,
        or the dev server restarted mid-import): nobody would ever read the
        flag, so the stop takes effect right away."""
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=timezone.now() - timedelta(minutes=30),
        )
        job = svc.cancel_job(job)
        self.assertEqual(job.status, ImportJob.Status.CANCELLED)
        self.assertIsNotNone(job.finished_at)
        # ...and a later delivery for it does nothing.
        self.assertIs(svc.run_job(job.pk), Outcome.SKIPPED)

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_cancel_running_job_that_never_reported_ends_it_immediately(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=None,
        )
        job = svc.cancel_job(job)
        self.assertEqual(job.status, ImportJob.Status.CANCELLED)
        self.assertIsNotNone(job.finished_at)

    def test_a_worker_finishing_after_a_stop_does_not_undo_the_cancellation(self):
        """The worker was taken for dead and the stop ended the job; when it
        turns out to be alive and completes its last entry, the user's
        cancellation wins and no 'finished' notification goes out."""
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )

        def cancelled_meanwhile(job_, deadline):
            ImportJob.objects.filter(pk=job_.pk).update(
                status=ImportJob.Status.CANCELLED,
                cancel_requested_at=timezone.now(),
                finished_at=timezone.now(),
            )
            job_.stats["files"] = {"files": 3}
            return Outcome.DONE

        with patch("workspace.imports.services.jobs._run_slice", cancelled_meanwhile):
            svc.run_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.CANCELLED)
        self.assertEqual(job.stats["files"]["files"], 3)
        self.assertFalse(Notification.objects.exists())

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_cancel_running_job_with_a_live_worker_only_flags_it(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=timezone.now() - timedelta(seconds=30),
        )
        job = svc.cancel_job(job)
        self.assertEqual(job.status, ImportJob.Status.RUNNING)
        self.assertIsNotNone(job.cancel_requested_at)

    def test_cancel_finished_job_is_refused(self):
        job = ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.COMPLETED
        )
        with self.assertRaises(svc.JobStatusRefuses):
            svc.cancel_job(job)

    def test_retry_creates_a_new_job_with_the_same_settings(self):
        failed = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.FAILED,
            options={
                "files": {
                    "source_path": "/Docs",
                    "destination": None,
                    "on_conflict": "skip",
                    "create_root_folder": True,
                }
            },
        )
        with patch("workspace.imports.services.jobs._enqueue"):
            new = svc.retry_job(failed)
        self.assertNotEqual(new.pk, failed.pk)
        self.assertEqual(new.options, failed.options)
        self.assertEqual(new.status, ImportJob.Status.PENDING)

    def test_retry_requires_a_failed_or_cancelled_job(self):
        done = ImportJob.objects.create(
            connection=self.conn, kinds=["files"], status=ImportJob.Status.COMPLETED
        )
        with self.assertRaises(svc.JobStatusRefuses):
            svc.retry_job(done)

    @override_settings(IMPORTS_JOB_RETENTION_DAYS=30)
    def test_purge_drops_old_error_reports_but_keeps_the_done_memory(self):
        old = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.COMPLETED,
            finished_at=timezone.now() - timedelta(days=31),
        )
        kept = ImportJobItem.objects.create(
            job=old, kind="files", remote_id="/a", status=ImportJobItem.Status.DONE
        )
        ImportJobItem.objects.create(
            job=old, kind="files", remote_id="/b", status=ImportJobItem.Status.FAILED
        )
        ImportJobItem.objects.create(
            job=old, kind="files", remote_id="/c", status=ImportJobItem.Status.SKIPPED
        )
        recent = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.COMPLETED,
            finished_at=timezone.now() - timedelta(days=2),
        )
        ImportJobItem.objects.create(
            job=recent, kind="files", remote_id="/d", status=ImportJobItem.Status.FAILED
        )
        self.assertEqual(purge_old_jobs.apply().result, {"deleted": 2})
        self.assertEqual(ImportJob.objects.count(), 2)
        self.assertEqual(
            set(ImportJobItem.objects.values_list("remote_id", flat=True)), {"/a", "/d"}
        )
        self.assertTrue(ImportJobItem.objects.filter(pk=kept.pk).exists())

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_stale_running_jobs_are_re_enqueued(self):
        stale = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=timezone.now() - timedelta(minutes=30),
        )
        other_conn = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Other",
            base_url="https://y/dav",
            username="b",
        )
        ImportJob.objects.create(
            connection=other_conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            self.assertEqual(recover_stale_jobs.apply().result, {"recovered": 1})
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[0].pk, stale.pk)
        stale.refresh_from_db()
        self.assertGreater(stale.heartbeat_at, timezone.now() - timedelta(minutes=1))
        # and the next scan leaves it alone
        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            self.assertEqual(recover_stale_jobs.apply().result, {"recovered": 0})

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_pending_jobs_whose_delivery_was_lost_are_re_enqueued(self):
        lost = ImportJob.objects.create(connection=self.conn, kinds=["files"])
        ImportJob.objects.filter(pk=lost.pk).update(
            created_at=timezone.now() - timedelta(hours=1)
        )
        other_conn = ImportConnection.objects.create(
            owner=self.user,
            provider="fake",
            name="Other",
            base_url="https://y/dav",
            username="b",
        )
        # Just created: its delivery is still on the way.
        ImportJob.objects.create(connection=other_conn, kinds=["files"])

        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            self.assertEqual(recover_stale_jobs.apply().result, {"recovered": 1})
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[0].pk, lost.pk)
        # ...and the next scan does not send it a second delivery.
        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            self.assertEqual(recover_stale_jobs.apply().result, {"recovered": 0})
        enqueue.assert_not_called()

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_overlapping_scans_enqueue_a_stale_job_once(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=timezone.now() - timedelta(minutes=30),
        )
        real_filter = ImportJob.objects.filter
        scans = []

        def list_then_recover_elsewhere(*args, **kwargs):
            queryset = real_filter(*args, **kwargs)
            if scans:
                return queryset
            scans.append(list(queryset))
            # Another scan recovers the job between this one's read and stamp.
            real_filter(pk=job.pk).update(heartbeat_at=timezone.now())
            return scans[0]

        with (
            patch.object(
                ImportJob.objects, "filter", side_effect=list_then_recover_elsewhere
            ),
            patch("workspace.imports.services.jobs._enqueue") as enqueue,
        ):
            self.assertEqual(svc.recover_stale_jobs(), 0)
        self.assertEqual([j.pk for j in scans[0]], [job.pk])
        enqueue.assert_not_called()

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_a_recovered_pending_job_runs_to_completion(self):
        job = ImportJob.objects.create(
            connection=self.conn, kinds=["files"], options={"files": {}}
        )
        ImportJob.objects.filter(pk=job.pk).update(
            created_at=timezone.now() - timedelta(hours=1)
        )
        with patch("workspace.imports.services.jobs._enqueue") as enqueue:
            svc.recover_stale_jobs()
        self.assertIs(svc.run_job(enqueue.call_args.args[0].pk), Outcome.DONE)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)

    def test_a_stop_racing_the_jobs_end_leaves_the_finished_job_unflagged(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        # The worker finishes after the view loaded the job, before the stop
        # reaches the database.
        ImportJob.objects.filter(pk=job.pk).update(
            status=ImportJob.Status.COMPLETED, finished_at=timezone.now()
        )

        job = svc.cancel_job(job)

        self.assertEqual(job.status, ImportJob.Status.COMPLETED)
        self.assertIsNone(job.cancel_requested_at)

    @override_settings(IMPORTS_BATCH_SECONDS=60)
    def test_a_recovered_job_resumes_and_finishes(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            options={"files": {}},
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=1),
            heartbeat_at=timezone.now() - timedelta(hours=1),
        )
        self.assertIs(svc.run_job(job.pk), Outcome.DONE)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)


class TaskTests(JobsTestCase):
    def test_eager_task_loops_over_paused_slices(self):
        with patch(
            "workspace.imports.services.jobs.run_job",
            side_effect=[Outcome.PAUSED, Outcome.PAUSED, Outcome.DONE],
        ) as run:
            result = run_import_job.apply(
                args=["00000000-0000-0000-0000-000000000000"]
            ).result
        self.assertEqual(result, {"status": "done"})
        self.assertEqual(run.call_count, 3)

    def test_worker_task_re_enqueues_itself_when_paused(self):
        with (
            patch(
                "workspace.imports.services.jobs.run_job", return_value=Outcome.PAUSED
            ),
            patch.object(run_import_job, "apply_async") as apply_async,
        ):
            # Bypass .apply() so the request is not flagged eager.
            result = run_import_job.run("00000000-0000-0000-0000-000000000000")
        self.assertEqual(result, {"status": "paused"})
        apply_async.assert_called_once()

    def test_summary_iterates_kinds_through_their_importer(self):
        job = ImportJob.objects.create(
            connection=self.conn,
            kinds=["files"],
            stats={"files": {"files": 2, "unchanged": 1, "failed": 1}},
        )
        self.assertEqual(svc.summarize(job), "2 files, 1 unchanged, 1 failed")
        job.stats = {}
        self.assertEqual(svc.summarize(job), "Nothing to import.")


class EagerLoopBoundTests(JobsTestCase):
    def test_eager_loop_gives_up_loudly_when_no_slice_progresses(self):
        with (
            patch(
                "workspace.imports.services.jobs.run_job", return_value=Outcome.PAUSED
            ),
            patch("workspace.imports.tasks._MAX_EAGER_SLICES", 3),
        ):
            with self.assertRaisesRegex(RuntimeError, "paused 3 times"):
                run_import_job.apply(
                    args=["00000000-0000-0000-0000-000000000000"], throw=True
                )


class FailedJobCountTests(TestCase):
    def test_counts_jobs_that_failed_inside_the_window_only(self):
        user = get_user_model().objects.create_user(username="jobcount", password="pw")
        conn = ImportConnection.objects.create(owner=user, provider="webdav", name="NC")
        ImportJob.objects.create(
            connection=conn,
            status=ImportJob.Status.FAILED,
            kinds=["files"],
            finished_at=timezone.now(),
        )
        # Failed long ago: outside the window even though the row still exists.
        ImportJob.objects.create(
            connection=conn,
            status=ImportJob.Status.FAILED,
            kinds=["files"],
            finished_at=timezone.now() - timedelta(hours=25),
        )
        ImportJob.objects.create(
            connection=conn,
            status=ImportJob.Status.COMPLETED,
            kinds=["files"],
            finished_at=timezone.now(),
        )

        since = timezone.now() - timedelta(hours=24)
        self.assertEqual(svc.failed_job_count(since), 1)
