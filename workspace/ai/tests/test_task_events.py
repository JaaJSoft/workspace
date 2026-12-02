"""What the stream tells someone about their own AI tasks."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from workspace.ai.models import AITask
from workspace.ai.services.ai_task import TaskNotPending, ai_task_lifecycle
from workspace.ai.sse_provider import AISSEProvider
from workspace.core.sse_registry import read_user_events

User = get_user_model()


def told(user):
    entries, _cursor = read_user_events(AISSEProvider.slug, user.pk, 0)
    return [event for _seq, event in entries]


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

        (event,) = told(self.owner)
        self.assertEqual(event["type"], "ai.task.completed")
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

        (event,) = told(self.owner)
        self.assertEqual(event["type"], "ai.task.failed")
        self.assertEqual(event["data"]["status"], "failed")
        self.assertEqual(event["data"]["error"], "no provider answered")

    def test_a_task_its_body_called_failed_is_told_as_failed(self):
        task = self._task()

        def body(ai_task):
            ai_task.status = AITask.Status.FAILED
            ai_task.error = "Unknown action"

        self._run(task, body)

        (event,) = told(self.owner)
        self.assertEqual(event["type"], "ai.task.failed")
        self.assertEqual(event["data"]["error"], "Unknown action")

    def test_a_task_delivered_twice_is_told_once(self):
        task = self._task()
        self._run(task, lambda ai_task: None)

        with self.assertRaises(TaskNotPending):
            self._run(task, lambda ai_task: None)

        self.assertEqual(len(told(self.owner)), 1)

    def test_a_chat_reply_is_told_to_nobody_here(self):
        """It belongs to its bot, which reads no stream."""
        task = self._task(task_type=AITask.TaskType.CHAT)

        self._run(task, lambda ai_task: None)

        self.assertEqual(told(self.owner), [])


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

        ((event, resume_point),) = AISSEProvider(self.owner, None).get_initial_events()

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
        self.assertIsNone(resume_point)

    def test_a_stream_opens_on_nothing_when_no_task_is_under_way(self):
        self.assertEqual(AISSEProvider(self.owner, None).get_initial_events(), [])

    def test_a_task_that_ends_reaches_the_open_stream(self):
        task = AITask.objects.create(
            owner=self.owner, task_type=AITask.TaskType.SUMMARIZE
        )
        provider = AISSEProvider(self.owner, None)
        provider.get_initial_events()

        with self.captureOnCommitCallbacks(execute=True):
            with ai_task_lifecycle(task.pk, log_label="Test task"):
                pass

        ((event, resume_point),) = provider.poll(None)
        self.assertEqual(event["type"], "ai.task.completed")
        self.assertEqual(event["data"]["uuid"], str(task.pk))
        self.assertEqual(resume_point, "1")
        self.assertEqual(provider.poll("dirty"), [])
