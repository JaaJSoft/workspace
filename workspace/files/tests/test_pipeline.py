"""The upload pipeline: every processor run on a file whose content landed."""

import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.core import events
from workspace.core.events import subscriber_name, subscriber_registry
from workspace.core.tests.subscribers import about
from workspace.files.events import FileCreated, FileUpdated, PreviewGenerated
from workspace.files.models import File, FileScan, ProcessingFailure
from workspace.files.services import processors as registry
from workspace.files.services import trash, tree
from workspace.files.services.content_writes import (
    replace_content_storage,
    update_content,
)
from workspace.files.services.processing_failures import MAX_ATTEMPTS
from workspace.files.services.processors import (
    STALLED_AFTER,
    queue_stalled,
    register_processor,
    run_pipeline,
    run_pipeline_on_event,
)
from workspace.files.tasks import catch_up, catch_up_file, process_file

from .catch_up import run_catch_up
from .stream import told

User = get_user_model()
Status = File.ProcessingStatus


class FakeProcessor:
    """Records what the pipeline asked of it; .txt files only."""

    def __init__(self, journal, name, *, fails=False):
        self.journal = journal
        self.name = name
        self.fails = fails

    def applies_to(self, file_obj):
        return file_obj.name.endswith(".txt")

    def process(self, file_obj):
        self.journal.append((self.name, "process", file_obj.pk))
        if self.fails:
            raise ValueError(f"{self.name} cannot read this")
        return True

    def forget(self, file_obj):
        self.journal.append((self.name, "forget", file_obj.pk))

    def enqueue(self, file_obj, names):
        self.journal.append((names, "enqueue", file_obj.pk))

    def pending(self, *, reanalyze=False):
        return File.objects.filter(node_type=File.NodeType.FILE, name__endswith=".txt")

    def register(self, *, order=registry.DEFAULT_ORDER, queued=False):
        register_processor(
            self.name,
            applies_to=self.applies_to,
            forget=self.forget,
            enqueue=self.enqueue if queued else None,
            pending=self.pending,
            process=self.process,
            order=order,
        )
        return self


class PipelineTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        registered = patch.dict(registry._PROCESSORS, clear=True)
        registered.start()
        self.addCleanup(registered.stop)
        self.journal = []

    def _processor(self, name, **kwargs):
        register = {k: kwargs.pop(k) for k in ("order", "queued") if k in kwargs}
        return FakeProcessor(self.journal, name, **kwargs).register(**register)

    def _upload(self, name="a.txt", body=b"x"):
        return tree.create_file(
            owner=self.user, name=name, content=ContentFile(body, name=name)
        )


class WritePathStatusTests(PipelineTestCase):
    def _status(self, file_obj):
        return File.objects.values_list("processing_status", flat=True).get(
            pk=file_obj.pk
        )

    def test_an_upload_is_pending(self):
        self.assertEqual(self._status(self._upload()), Status.PENDING)

    def test_a_file_created_empty_is_ready(self):
        f = tree.create_file(owner=self.user, name="empty.txt")

        self.assertEqual(self._status(f), Status.READY)

    def test_a_folder_is_ready(self):
        folder = tree.create_folder(owner=self.user, name="docs")

        self.assertEqual(self._status(folder), Status.READY)

    def test_replacing_the_content_makes_the_file_pending_again(self):
        f = self._upload()
        File.objects.filter(pk=f.pk).update(processing_status=Status.READY)

        update_content(f, ContentFile(b"new", name="a.txt"), name="a.txt")

        self.assertEqual(self._status(f), Status.PENDING)

    def test_a_streamed_replacement_makes_the_file_pending_again(self):
        f = self._upload()
        File.objects.filter(pk=f.pk).update(processing_status=Status.READY)

        replace_content_storage(
            f, storage_path=f.content.name, size=1, content_hash="0" * 64
        )

        self.assertEqual(self._status(f), Status.PENDING)

    def test_replacing_the_content_drops_every_processor_failure(self):
        f = self._upload()
        for processor in ("thumbnails", "media_info"):
            ProcessingFailure.objects.create(
                file=f,
                processor=processor,
                attempts=MAX_ATTEMPTS,
                last_attempt_at=timezone.now(),
            )

        update_content(f, ContentFile(b"new", name="a.txt"), name="a.txt")

        self.assertFalse(ProcessingFailure.objects.exists())


class RunPipelineTests(PipelineTestCase):
    def test_runs_every_processor_in_order_and_settles_the_file(self):
        self._processor("late", order=200)
        self._processor("early", order=0)
        self._processor("middle")
        f = self._upload()

        self.assertEqual(run_pipeline(f.uuid), Status.READY)

        self.assertEqual(
            [name for name, _, _ in self.journal], ["early", "middle", "late"]
        )
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.READY)

    def test_a_processor_that_does_not_apply_forgets_the_file(self):
        self._processor("notes")
        f = self._upload("photo.jpg")

        run_pipeline(f.uuid)

        self.assertEqual(self.journal, [("notes", "forget", f.pk)])

    def test_a_queued_processor_is_handed_the_file_instead_of_run(self):
        self._processor("faces", queued=True)
        f = self._upload()

        run_pipeline(f.uuid)

        self.assertEqual(self.journal, [(["faces"], "enqueue", f.pk)])

    def _queued_by(self, enqueue, *names):
        for name in names:
            register_processor(
                name,
                applies_to=lambda f, name=name: (
                    f.name.endswith(".txt") or name == "any"
                ),
                enqueue=enqueue,
                pending=File.objects.none,
                process=self.fail_if_called,
            )

    def test_processors_queued_by_one_function_are_handed_over_together(self):
        calls = []

        def enqueue(file_obj, names):
            calls.append((file_obj.name, names))

        self._queued_by(enqueue, "faces", "any", "tags")

        run_pipeline(self._upload("a.txt").uuid)
        # Only the ones that apply.
        run_pipeline(self._upload("b.jpg").uuid)

        self.assertEqual(
            calls, [("a.txt", ["faces", "any", "tags"]), ("b.jpg", ["any"])]
        )

    def test_the_hand_over_waits_for_every_step(self):
        self._processor("faces", order=0, queued=True)
        self._processor("notes")
        f = self._upload()

        run_pipeline(f.uuid)

        self.assertEqual(
            self.journal, [("notes", "process", f.pk), (["faces"], "enqueue", f.pk)]
        )

    def test_a_file_that_cannot_be_queued_does_not_stop_the_others(self):
        def broker_down(file_obj, names):
            raise ConnectionError("broker down")

        self._queued_by(broker_down, "faces", "tags")
        self._processor("scores", queued=True)
        f = self._upload()

        with self.assertLogs(registry.logger, "ERROR") as logs:
            self.assertEqual(run_pipeline(f.uuid), Status.READY)

        self.assertEqual(self.journal, [(["scores"], "enqueue", f.pk)])
        self.assertIn(f"Could not queue faces, tags for {f.uuid}", logs.output[0])

    def test_a_catch_up_only_processor_is_left_out(self):
        register_processor(
            "hash", pending=File.objects.none, process=self.fail_if_called
        )
        f = self._upload()

        self.assertEqual(run_pipeline(f.uuid), Status.READY)

    def fail_if_called(self, file_obj):
        raise AssertionError("the pipeline must not run a catch-up-only processor")

    def test_a_disabled_processor_is_left_out(self):
        register_processor(
            "off",
            applies_to=lambda f: True,
            pending=File.objects.none,
            process=self.fail_if_called,
            enabled=lambda: False,
        )
        f = self._upload()

        self.assertEqual(run_pipeline(f.uuid), Status.READY)

    def test_a_failing_processor_does_not_stop_the_next_one(self):
        self._processor("broken", order=0, fails=True)
        self._processor("healthy")
        f = self._upload()

        self.assertEqual(run_pipeline(f.uuid), Status.READY)

        self.assertIn(("healthy", "process", f.pk), self.journal)
        failure = ProcessingFailure.objects.get(file=f)
        self.assertEqual((failure.processor, failure.attempts), ("broken", 1))
        self.assertIn("cannot read this", failure.last_error)

    def test_a_replacement_mid_run_leaves_the_file_to_its_own_pipeline(self):
        """The write that replaced the content set the file back to pending and
        queued a pipeline of its own: this run must neither go on reading nor
        call the new bytes ready."""

        def replace_then_process(file_obj):
            update_content(file_obj, ContentFile(b"newer", name="a.txt"), name="a.txt")
            self.journal.append(("first", "process", file_obj.pk))
            return True

        register_processor(
            "first",
            applies_to=lambda f: True,
            pending=File.objects.none,
            process=replace_then_process,
            order=0,
        )
        self._processor("queued", order=0, queued=True)
        self._processor("second")
        f = self._upload()

        self.assertIsNone(run_pipeline(f.uuid))

        self.assertEqual(self.journal, [("first", "process", f.pk)])
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.PENDING)

    def test_a_trashed_file_is_left_for_after_its_restore(self):
        self._processor("any")
        f = self._upload()
        trash.soft_delete(f, acting_user=self.user)

        self.assertIsNone(run_pipeline(f.uuid))

        self.assertEqual(self.journal, [])
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.PENDING)

    def test_nothing_to_run_on(self):
        self._processor("any")
        folder = tree.create_folder(owner=self.user, name="docs")

        for file_uuid in (folder.uuid, "00000000-0000-0000-0000-000000000000", "nope"):
            with self.subTest(file_uuid=file_uuid):
                self.assertIsNone(run_pipeline(file_uuid))
        self.assertEqual(self.journal, [])

    def test_the_task_reports_the_settled_status(self):
        self._processor("any")
        f = self._upload()

        self.assertEqual(
            process_file.apply(args=[str(f.uuid)]).get(), {"status": Status.READY}
        )


class SamePictureTests(PipelineTestCase):
    """A converted file is offered to ``carry_over`` first."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _carrying(self, name, *, keeps=True, raises=False, applies=True):
        def carry_over(file_obj, previous_hash):
            self.journal.append((name, "carry_over", previous_hash))
            if raises:
                raise ValueError("cannot carry over")
            return keeps

        fake = FakeProcessor(self.journal, name)
        register_processor(
            name,
            applies_to=fake.applies_to if applies else None,
            pending=fake.pending,
            process=fake.process,
            carry_over=carry_over,
        )

    def test_what_is_carried_over_is_not_read_again(self):
        self._carrying("faces")
        f = self._upload()

        self.assertEqual(
            run_pipeline(f.uuid, converted_from="old", converted_to=f.content_hash),
            Status.READY,
        )

        self.assertEqual(self.journal, [("faces", "carry_over", "old")])

    def test_nothing_to_carry_over_is_read(self):
        self._carrying("faces", keeps=False)
        f = self._upload()

        run_pipeline(f.uuid, converted_from="old", converted_to=f.content_hash)

        self.assertEqual(
            self.journal,
            [("faces", "carry_over", "old"), ("faces", "process", f.pk)],
        )

    def test_a_failed_carry_over_reads_the_file(self):
        self._carrying("faces", raises=True)
        f = self._upload()

        run_pipeline(f.uuid, converted_from="old", converted_to=f.content_hash)

        self.assertIn(("faces", "process", f.pk), self.journal)

    def test_bytes_written_after_the_conversion_are_read(self):
        self._carrying("faces")
        f = self._upload()

        run_pipeline(f.uuid, converted_from="old", converted_to="converted")

        self.assertEqual(self.journal, [("faces", "process", f.pk)])

    def test_other_bytes_are_never_offered(self):
        self._carrying("faces")
        f = self._upload()

        run_pipeline(f.uuid)

        self.assertEqual(self.journal, [("faces", "process", f.pk)])

    def test_a_processor_outside_the_pipeline_is_offered_too(self):
        # Its analysis follows another step's (people after faces), and would
        # otherwise be read again by the catch-up.
        self._carrying("appearances", applies=False)
        f = self._upload()

        run_pipeline(f.uuid, converted_from="old", converted_to=f.content_hash)

        self.assertEqual(self.journal, [("appearances", "carry_over", "old")])

    def test_the_replacement_says_which_bytes_it_was_converted_from(self):
        f = self._upload()
        previous = f.content_hash

        with self.captureOnCommitCallbacks(execute=True):
            update_content(f, ContentFile(b"y", name="a.txt"), converted_from=previous)
            converted = f.content_hash
            update_content(f, ContentFile(b"z", name="a.txt"))

        updates = [data for kind, data in told(self.user) if kind == FileUpdated.type]
        self.assertEqual([data["converted_from"] for data in updates], [previous, None])
        # Each says which bytes it is about, though the second landed before
        # the first went out.
        self.assertEqual(
            [data["content_hash"] for data in updates], [converted, f.content_hash]
        )

    def test_the_event_hands_it_to_the_pipeline(self):
        self._carrying("faces")
        f = self._upload()

        run_pipeline_on_event(
            about(FileUpdated, f.pk, converted_from="old", content_hash=f.content_hash)
        )

        self.assertEqual(self.journal, [("faces", "carry_over", "old")])


class AnnouncementTestCase(PipelineTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _run_and_announce(self, file_obj):
        with self.captureOnCommitCallbacks(execute=True):
            return run_pipeline(file_obj.uuid)


class SettledAnnouncementTests(AnnouncementTestCase):
    """Open listings take their spinner down on this push, not on a reload."""

    def test_a_settled_file_is_announced(self):
        self._processor("any")
        f = self._upload()

        self._run_and_announce(f)

        self.assertEqual(
            told(self.user),
            [("files.processing.settled", {"file": str(f.pk), "actor": None})],
        )

    @patch.object(registry, "emit")
    def test_a_run_overtaken_by_a_replacement_announces_nothing(self, emit):
        """The replacement's own pipeline settles the new bytes and announces them."""

        def replace(file_obj):
            update_content(file_obj, ContentFile(b"newer", name="a.txt"), name="a.txt")
            return True

        register_processor(
            "replacer",
            applies_to=lambda f: True,
            pending=File.objects.none,
            process=replace,
        )
        f = self._upload()

        run_pipeline(f.uuid)

        emit.assert_not_called()

    @patch.object(events, "push_event", side_effect=ConnectionError("cache down"))
    def test_a_failed_announcement_does_not_unsettle_the_file(self, push):
        self._processor("any")
        f = self._upload()

        # The test runner logs what the database wrapper would.
        with self.assertLogs("django.test", "ERROR"):
            self.assertEqual(self._run_and_announce(f), Status.READY)

        push.assert_called_once()
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.READY)


class StepAnnouncementTests(AnnouncementTestCase):
    """A step that declares an event emits it as soon as it stored its result."""

    def _announcing(self, name, *, stores=True, order=registry.DEFAULT_ORDER):
        def process(file_obj):
            self.journal.append((name, "process", file_obj.pk))
            return stores

        register_processor(
            name,
            applies_to=lambda f: True,
            pending=File.objects.none,
            process=process,
            order=order,
            announce=PreviewGenerated,
        )

    def test_the_event_goes_out_before_the_later_steps_run(self):
        self._announcing("thumbs", order=10)
        self._processor("slow")
        f = self._upload()

        with patch.object(
            registry,
            "emit",
            side_effect=lambda event_cls, file_obj: self.journal.append(
                ("push", event_cls.type, file_obj.pk)
            ),
        ):
            run_pipeline(f.uuid)

        self.assertEqual(
            self.journal,
            [
                ("thumbs", "process", f.pk),
                ("push", "files.preview.generated", f.pk),
                ("slow", "process", f.pk),
                ("push", "files.processing.settled", f.pk),
            ],
        )

    def test_a_step_that_stored_something_is_announced_then_the_file(self):
        self._announcing("thumbs", order=10)
        f = self._upload()

        self._run_and_announce(f)

        about_the_file = {"file": str(f.pk), "actor": None}
        self.assertEqual(
            told(self.user),
            [
                ("files.preview.generated", about_the_file),
                ("files.processing.settled", about_the_file),
            ],
        )

    def test_a_step_that_stored_nothing_announces_nothing(self):
        self._announcing("thumbs", stores=False)
        f = self._upload()

        self._run_and_announce(f)

        self.assertEqual(
            [name for name, _data in told(self.user)],
            ["files.processing.settled"],
        )

    @patch.object(events, "push_event", side_effect=ConnectionError("cache down"))
    def test_a_failed_announcement_does_not_stop_the_pipeline(self, push):
        self._announcing("thumbs", order=10)
        self._processor("slow")
        f = self._upload()

        with self.assertLogs("django.test", "ERROR"):
            self.assertEqual(self._run_and_announce(f), Status.READY)

        self.assertEqual(push.call_count, 2)
        self.assertIn(("slow", "process", f.pk), self.journal)


class PipelineDispatchTests(PipelineTestCase):
    def test_subscribed_to_uploads_and_content_replacements(self):
        subscriber = subscriber_registry.get(subscriber_name(run_pipeline_on_event))

        self.assertEqual(
            set(subscriber.patterns), {"files.file.created", "files.file.updated"}
        )

    def test_an_upload_runs_the_pipeline(self):
        self._processor("any")
        f = self._upload()

        run_pipeline_on_event(about(FileCreated, f.pk))

        self.assertIn(("any", "process", f.pk), self.journal)
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.READY)

    def test_a_folder_runs_nothing(self):
        self._processor("any")
        folder = tree.create_folder(owner=self.user, name="docs")

        run_pipeline_on_event(about(FileCreated, folder.pk))

        self.assertEqual(self.journal, [])

    def test_a_file_gone_since_runs_nothing(self):
        run_pipeline_on_event(about(FileCreated, uuid.uuid4()))

    def test_a_committed_upload_runs_the_whole_pipeline(self):
        self._processor("any")

        with self.captureOnCommitCallbacks(execute=True):
            f = self._upload()

        self.assertEqual(self.journal, [("any", "process", f.pk)])
        f.refresh_from_db()
        self.assertEqual(f.processing_status, Status.READY)


class StalledPipelineTests(PipelineTestCase):
    def _age(self, file_obj, by):
        File.objects.filter(pk=file_obj.pk).update(updated_at=timezone.now() - by)

    def _queued(self, **kwargs):
        with patch.object(process_file, "apply_async") as queue:
            count = queue_stalled(**kwargs)
        return count, [c.kwargs["args"] for c in queue.call_args_list]

    def test_a_file_left_pending_is_queued_again(self):
        f = self._upload()
        self._age(f, STALLED_AFTER + timedelta(minutes=1))

        self.assertEqual(self._queued(), (1, [[str(f.pk)]]))

    def test_a_file_left_processing_is_queued_again(self):
        f = self._upload()
        File.objects.filter(pk=f.pk).update(processing_status=Status.PROCESSING)
        self._age(f, STALLED_AFTER + timedelta(minutes=1))

        self.assertEqual(self._queued()[0], 1)

    def test_a_recent_upload_is_left_to_its_own_pipeline(self):
        self._upload()

        self.assertEqual(self._queued(), (0, []))

    def test_settled_and_trashed_files_are_left_alone(self):
        ready = self._upload("ready.txt")
        File.objects.filter(pk=ready.pk).update(processing_status=Status.READY)
        trashed = self._upload("trashed.txt")
        trash.soft_delete(trashed, acting_user=self.user)
        for f in (ready, trashed):
            self._age(f, STALLED_AFTER + timedelta(minutes=1))

        self.assertEqual(self._queued(), (0, []))

    def test_the_hourly_pass_requeues_them(self):
        f = self._upload()
        self._age(f, STALLED_AFTER + timedelta(minutes=1))

        with (
            patch.object(process_file, "apply_async") as queue,
            patch.object(catch_up_file, "apply_async"),
        ):
            stats = catch_up.apply().get()

        self.assertEqual(stats["pipeline"], 1)
        self.assertEqual(queue.call_args.kwargs["args"], [str(f.pk)])
        self.assertIsNotNone(queue.call_args.kwargs["expires"])

    def test_a_pass_limited_to_named_processors_does_not(self):
        self._processor("any")
        f = self._upload()
        self._age(f, STALLED_AFTER + timedelta(minutes=1))

        with (
            patch.object(process_file, "apply_async") as queue,
            patch.object(catch_up_file, "apply_async"),
        ):
            stats = catch_up.apply(kwargs={"names": ["any"]}).get()

        self.assertNotIn("pipeline", stats)
        queue.assert_not_called()


class ParkingTests(PipelineTestCase):
    def test_a_file_failing_for_good_stops_being_retried(self):
        """Any registered processor gets the budget, not just thumbnails."""
        self._processor("broken", fails=True)
        f = self._upload()

        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.assertEqual(run_catch_up("broken"), 1, f"pass {attempt}")

        self.assertEqual(run_catch_up("broken"), 0, "budget spent")
        self.assertEqual(
            ProcessingFailure.objects.get(file=f, processor="broken").attempts,
            MAX_ATTEMPTS,
        )
        self.assertEqual(
            registry.get_processor("broken").pending_files(reanalyze=True).count(),
            1,
            "a forced reanalysis still reaches it",
        )

    def test_a_file_parked_by_one_processor_stays_pending_for_the_others(self):
        self._processor("broken", fails=True)
        self._processor("healthy")
        f = self._upload()
        ProcessingFailure.objects.create(
            file=f,
            processor="broken",
            attempts=MAX_ATTEMPTS,
            last_attempt_at=timezone.now(),
        )

        self.assertEqual(run_catch_up("healthy"), 1)


class ProcessingStatusApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="api", password="p")
        self.client.force_authenticate(user=self.user)

    def _status(self, file_obj):
        resp = self.client.get(f"/api/v1/files/{file_obj.uuid}")
        self.assertEqual(resp.status_code, 200)
        return resp.json()["processing_status"]

    def test_an_upload_reads_pending_until_its_pipeline_ran(self):
        f = tree.create_file(
            owner=self.user, name="a.txt", content=ContentFile(b"x", name="a.txt")
        )
        self.assertEqual(self._status(f), "pending")

        run_pipeline(f.uuid)

        self.assertEqual(self._status(f), "ready")

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantined_file_reads_quarantined(self):
        f = tree.create_file(
            owner=self.user, name="a.txt", content=ContentFile(b"x", name="a.txt")
        )
        File.objects.filter(pk=f.pk).update(processing_status=Status.READY)
        FileScan.objects.create(
            file=f,
            status=FileScan.Status.INFECTED,
            content_hash=f.content_hash,
            scanned_at=timezone.now(),
        )

        self.assertEqual(self._status(f), "quarantined")
