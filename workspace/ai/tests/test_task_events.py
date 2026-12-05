"""What the stream tells someone about their own AI tasks."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.ai.models import AITask
from workspace.ai.services.ai_task import (
    TaskNotPending,
    ai_task_lifecycle,
    open_task,
)
from workspace.ai.services.dispatch import dispatch
from workspace.ai.sse_provider import AISSEProvider
from workspace.ai.tasks.housekeeping import purge_ai_tasks
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.streams import OpenStream

User = get_user_model()


CREATED = "ai.task.created"
STARTED = "ai.task.started"
COMPLETED = "ai.task.completed"
FAILED = "ai.task.failed"
DELETED = "ai.task.deleted"


def told(user):
    entries, _position = read_user_events(AISSEProvider.slug, getattr(user, "pk", user))
    return [event for _position, event in entries]


def types(user):
    return [event["type"] for event in told(user)]


class TaskEventTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")

    def tearDown(self):
        cache.clear()

    def _task(self, task_type=AITask.TaskType.SUMMARIZE, **fields):
        return AITask.objects.create(owner=self.owner, task_type=task_type, **fields)

    def _run(self, task, body):
        with self.captureOnCommitCallbacks(execute=True):
            with ai_task_lifecycle(task.pk, log_label="Test task") as ai_task:
                body(ai_task)

    def test_a_task_that_ends_well_is_told_to_its_owner(self):
        task = self._task()

        self._run(task, lambda ai_task: setattr(ai_task, "result", "A summary."))

        _started, event = told(self.owner)
        self.assertEqual(event["type"], COMPLETED)
        self.assertEqual(event["subject"], str(task.pk))
        self.assertIsNone(event["actor"])
        self.assertEqual(
            event["data"],
            {
                "uuid": str(task.pk),
                "task_type": "summarize",
                "status": "completed",
                "result": "A summary.",
                "error": "",
            },
        )
        self.assertEqual(told(self.other), [])

    def test_a_task_whose_body_raises_is_told_as_failed(self):
        task = self._task()

        def body(ai_task):
            raise ValueError("no provider answered")

        with (
            self.assertRaises(ValueError),
            self.assertLogs("workspace.ai.services.ai_task", level="ERROR"),
        ):
            self._run(task, body)

        _started, event = told(self.owner)
        self.assertEqual(event["type"], FAILED)
        self.assertEqual(event["data"]["status"], "failed")
        self.assertEqual(event["data"]["error"], "no provider answered")

    def test_a_task_its_body_called_failed_is_told_as_failed(self):
        task = self._task()

        def body(ai_task):
            ai_task.status = AITask.Status.FAILED
            ai_task.error = "Unknown action"

        self._run(task, body)

        _started, event = told(self.owner)
        self.assertEqual(event["type"], FAILED)
        self.assertEqual(event["data"]["error"], "Unknown action")

    def test_a_task_delivered_twice_is_told_once(self):
        task = self._task()
        self._run(task, lambda ai_task: None)

        with self.assertRaises(TaskNotPending):
            self._run(task, lambda ai_task: None)

        self.assertEqual(types(self.owner), [STARTED, COMPLETED])

    def test_a_task_a_worker_takes_is_told_as_started(self):
        task = self._task()

        def body(ai_task):
            raise ValueError("stop here")

        with (
            self.assertRaises(ValueError),
            self.assertLogs("workspace.ai.services.ai_task", level="ERROR"),
        ):
            self._run(task, body)

        started = told(self.owner)[0]
        self.assertEqual(started["type"], STARTED)
        self.assertEqual(started["subject"], str(task.pk))
        self.assertIsNone(started["actor"])
        self.assertEqual(
            started["data"], {"uuid": str(task.pk), "task_type": "summarize"}
        )

    def test_a_task_asked_for_is_told_before_any_worker_has_it(self):
        with (
            patch("workspace.ai.tasks.mail.summarize.delay"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            task = dispatch(owner=self.owner, task_type=AITask.TaskType.SUMMARIZE)

        (event,) = told(self.owner)
        self.assertEqual(event["type"], CREATED)
        self.assertEqual(
            event["data"], {"uuid": str(task.pk), "task_type": "summarize"}
        )
        self.assertEqual(told(self.other), [])

    def test_a_task_no_worker_could_be_given_is_told_as_failed(self):
        with (
            patch(
                "workspace.ai.tasks.mail.summarize.delay", side_effect=ConnectionError
            ),
            self.captureOnCommitCallbacks(execute=True),
            self.assertRaises(ConnectionError),
        ):
            dispatch(owner=self.owner, task_type=AITask.TaskType.SUMMARIZE)

        self.assertEqual(types(self.owner), [CREATED, FAILED])

    def test_a_task_its_caller_runs_itself_starts_as_it_is_created(self):
        with self.captureOnCommitCallbacks(execute=True):
            task = open_task(self.owner, AITask.TaskType.SUMMARIZE, {}, running=True)

        self.assertEqual(task.status, AITask.Status.RUNNING)
        self.assertIsNotNone(task.started_at)
        self.assertEqual(types(self.owner), [CREATED, STARTED])

    def test_a_task_of_a_bot_is_told_to_nobody_here(self):
        """A reply in a chat and a check-in on a goal belong to their bot,
        which reads no stream."""
        for task_type in (AITask.TaskType.CHAT, AITask.TaskType.AGENT):
            with self.subTest(task_type=task_type):
                with self.captureOnCommitCallbacks(execute=True):
                    task = open_task(self.owner, task_type, {})
                self._run(task, lambda ai_task: None)

                self.assertEqual(told(self.owner), [])


class TaskPurgedTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="owner", password="pw")

    def tearDown(self):
        cache.clear()

    def _ended_long_ago(self, task_type=AITask.TaskType.SUMMARIZE):
        return AITask.objects.create(
            owner=self.owner,
            task_type=task_type,
            status=AITask.Status.COMPLETED,
            completed_at=timezone.now() - timedelta(days=400),
            raw_messages={"messages": ["a long conversation"]},
        )

    def test_a_purged_task_is_told_to_its_owner_as_deleted(self):
        task = self._ended_long_ago()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(purge_ai_tasks()["deleted"], 1)

        (event,) = told(self.owner)
        self.assertEqual(event["type"], DELETED)
        self.assertEqual(event["data"], {"uuid": str(task.pk)})
        self.assertEqual(event["subject"], str(task.pk))
        self.assertIsNone(event["actor"])

    def test_a_purged_task_of_a_bot_is_told_to_nobody(self):
        self._ended_long_ago(AITask.TaskType.CHAT)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(purge_ai_tasks()["deleted"], 1)

        self.assertEqual(told(self.owner), [])

    def test_the_purge_reads_no_stored_conversation(self):
        """A purged row is loaded to be announced: without what it stored,
        which is most of its weight."""
        self._ended_long_ago()
        with CaptureQueriesContext(connection) as queries:
            purge_ai_tasks()

        (loaded,) = [
            query["sql"] for query in queries if query["sql"].startswith("SELECT")
        ]
        self.assertNotIn("raw_messages", loaded)

    def test_tasks_going_with_their_owners_account_are_told_to_nobody(self):
        self._ended_long_ago()
        owner = self.owner.pk
        with self.captureOnCommitCallbacks(execute=True):
            self.owner.delete()

        self.assertEqual(told(owner), [])

    def test_so_are_those_of_accounts_deleted_several_at_once(self):
        """The admin deletes a selection of accounts as one queryset."""
        self._ended_long_ago()
        owner = self.owner.pk
        with self.captureOnCommitCallbacks(execute=True):
            User.objects.filter(pk=owner).delete()

        self.assertEqual(told(owner), [])


class AISSEProviderTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.other = User.objects.create_user(username="other", password="pw")

    def tearDown(self):
        cache.clear()

    def test_a_stream_opens_on_the_tasks_under_way(self):
        pending = AITask.objects.create(
            owner=self.owner, task_type=AITask.TaskType.SUMMARIZE
        )
        AITask.objects.create(
            owner=self.owner,
            task_type=AITask.TaskType.SUMMARIZE,
            status=AITask.Status.COMPLETED,
        )
        AITask.objects.create(owner=self.other, task_type=AITask.TaskType.SUMMARIZE)

        (event,) = AISSEProvider(self.owner).get_initial_events()

        self.assertEqual(event["type"], "ai.active_tasks.changed")
        self.assertEqual(
            event["data"],
            {
                "tasks": [
                    {
                        "uuid": str(pending.pk),
                        "task_type": "summarize",
                        "status": "pending",
                    }
                ]
            },
        )

    def test_a_stream_opens_on_nothing_when_no_task_is_under_way(self):
        self.assertEqual(AISSEProvider(self.owner).get_initial_events(), [])

    def test_a_task_that_ends_reaches_the_open_stream(self):
        task = AITask.objects.create(
            owner=self.owner, task_type=AITask.TaskType.SUMMARIZE
        )
        stream = OpenStream(self.owner, AISSEProvider.slug)
        stream.open()

        with self.captureOnCommitCallbacks(execute=True):
            with ai_task_lifecycle(task.pk, log_label="Test task"):
                pass

        (started, _), (completed, data) = stream.wake()
        self.assertEqual((started, completed), (STARTED, COMPLETED))
        self.assertEqual(data["uuid"], str(task.pk))
        self.assertEqual(stream.wake(), [])
