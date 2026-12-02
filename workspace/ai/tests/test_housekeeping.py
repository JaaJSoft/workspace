"""Tests for the AI housekeeping tasks (workspace.ai.tasks.housekeeping)."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from workspace.ai.models import AITask
from workspace.ai.tasks.housekeeping import close_stale_tasks, purge_ai_tasks
from workspace.core.sse_registry import read_user_events

User = get_user_model()


@override_settings(AI_TASK_RETENTION_DAYS=30)
class PurgeAiTasksTests(TestCase):
    """Behavioural tests for the periodic AITask purge."""

    def setUp(self):
        self.user = User.objects.create_user(username="purgeuser", password="pw")
        self.now = timezone.now()
        self.old = self.now - timedelta(days=60)  # well past retention

    def _make_task(self, *, status, completed_at, created_at=None):
        task = AITask.objects.create(
            owner=self.user,
            task_type=AITask.TaskType.SUMMARIZE,
            status=status,
            input_data={},
        )
        # ``created_at`` is auto_now_add; force it after creation.
        update_fields = ["completed_at"]
        task.completed_at = completed_at
        if created_at is not None:
            task.created_at = created_at
            update_fields.append("created_at")
        AITask.objects.filter(pk=task.pk).update(
            **{f: getattr(task, f) for f in update_fields}
        )
        task.refresh_from_db()
        return task

    def test_purges_old_completed_task(self):
        old_done = self._make_task(
            status=AITask.Status.COMPLETED,
            completed_at=self.old,
            created_at=self.old,
        )
        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(AITask.objects.filter(pk=old_done.pk).exists())

    def test_purges_old_failed_task(self):
        old_failed = self._make_task(
            status=AITask.Status.FAILED,
            completed_at=self.old,
            created_at=self.old,
        )
        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(AITask.objects.filter(pk=old_failed.pk).exists())

    def test_keeps_old_processing_task(self):
        """Regression: a long-running RUNNING task created more than the
        retention window ago must NOT be deleted - it is still in flight."""
        in_flight = self._make_task(
            status=AITask.Status.RUNNING,
            completed_at=None,
            created_at=self.old,
        )
        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(AITask.objects.filter(pk=in_flight.pk).exists())

    def test_keeps_old_pending_task(self):
        """Regression: a PENDING task that has not been picked up yet must
        not be silently deleted just because it sat in the queue too long."""
        queued = self._make_task(
            status=AITask.Status.PENDING,
            completed_at=None,
            created_at=self.old,
        )
        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(AITask.objects.filter(pk=queued.pk).exists())

    def test_keeps_recently_completed_task(self):
        recent = self._make_task(
            status=AITask.Status.COMPLETED,
            completed_at=self.now - timedelta(days=5),
        )
        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(AITask.objects.filter(pk=recent.pk).exists())

    def test_delete_is_the_only_pass_no_separate_count(self):
        """The purge reads the deleted-row total from delete()'s own return
        rather than a preceding count(). Nothing cascades onto AITask, so a
        standalone COUNT query would be pure waste - guard against one
        creeping back in."""
        self._make_task(
            status=AITask.Status.COMPLETED,
            completed_at=self.old,
            created_at=self.old,
        )

        with CaptureQueriesContext(connection) as ctx:
            result = purge_ai_tasks()

        self.assertEqual(result["deleted"], 1)
        count_queries = [q for q in ctx.captured_queries if "COUNT" in q["sql"].upper()]
        self.assertEqual(count_queries, [])

    def test_purges_only_terminal_old_tasks_in_mixed_set(self):
        """End-to-end: in a queryset that mixes terminal/non-terminal and
        old/new rows, only the terminal-and-old ones disappear."""
        old_done = self._make_task(
            status=AITask.Status.COMPLETED,
            completed_at=self.old,
            created_at=self.old,
        )
        old_failed = self._make_task(
            status=AITask.Status.FAILED,
            completed_at=self.old,
            created_at=self.old,
        )
        old_running = self._make_task(
            status=AITask.Status.RUNNING,
            completed_at=None,
            created_at=self.old,
        )
        recent_done = self._make_task(
            status=AITask.Status.COMPLETED,
            completed_at=self.now,
        )

        result = purge_ai_tasks()
        self.assertEqual(result["deleted"], 2)

        surviving = set(AITask.objects.values_list("pk", flat=True))
        self.assertIn(old_running.pk, surviving)
        self.assertIn(recent_done.pk, surviving)
        self.assertNotIn(old_done.pk, surviving)
        self.assertNotIn(old_failed.pk, surviving)


class CloseStaleTasksTests(TestCase):
    """A task whose worker died stays RUNNING: the sweep closes it."""

    def setUp(self):
        self.user = User.objects.create_user(username="sweepuser", password="pw")

    def _running(self, age, *, queued=timedelta(0), task_type=AITask.TaskType.CHAT):
        task = AITask.objects.create(
            owner=self.user,
            task_type=task_type,
            status=AITask.Status.RUNNING,
        )
        now = timezone.now()
        AITask.objects.filter(pk=task.pk).update(
            created_at=now - age - queued, started_at=now - age
        )
        return task

    def test_a_task_claimed_lately_after_a_long_wait_in_the_queue_is_left_alone(self):
        recent = self._running(timedelta(minutes=5), queued=timedelta(hours=3))

        self.assertEqual(close_stale_tasks.apply().result, {"closed": 0})

        recent.refresh_from_db()
        self.assertEqual(recent.status, AITask.Status.RUNNING)

    def test_a_task_never_stamped_as_claimed_is_judged_on_its_creation(self):
        stale = self._running(timedelta(hours=3))
        AITask.objects.filter(pk=stale.pk).update(started_at=None)

        self.assertEqual(close_stale_tasks.apply().result, {"closed": 1})

    def test_a_task_running_for_hours_is_failed(self):
        stale = self._running(timedelta(hours=3), task_type=AITask.TaskType.SUMMARIZE)
        cache.clear()

        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(close_stale_tasks.apply().result, {"closed": 1})

        stale.refresh_from_db()
        self.assertEqual(stale.status, AITask.Status.FAILED)
        self.assertIsNotNone(stale.completed_at)
        self.assertTrue(stale.error)
        # Its owner's page stops waiting for it.
        entries, _cursor = read_user_events("ai", self.user.pk, 0)
        self.assertEqual(
            [(event["type"], event["data"]["uuid"]) for _seq, event in entries],
            [("ai.task.failed", str(stale.pk))],
        )
        cache.clear()

    def test_a_task_running_within_the_time_limit_is_left_alone(self):
        recent = self._running(timedelta(minutes=20))

        self.assertEqual(close_stale_tasks.apply().result, {"closed": 0})

        recent.refresh_from_db()
        self.assertEqual(recent.status, AITask.Status.RUNNING)
        self.assertIsNone(recent.completed_at)

    def test_a_closed_stale_task_is_purged_in_time(self):
        """The sweep is what lets the retention purge reach it at all."""
        stale = self._running(timedelta(days=120))
        close_stale_tasks.apply()
        AITask.objects.filter(pk=stale.pk).update(
            completed_at=timezone.now() - timedelta(days=120)
        )
        purge_ai_tasks()
        self.assertFalse(AITask.objects.filter(pk=stale.pk).exists())
