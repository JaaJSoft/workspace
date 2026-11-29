"""The migration that renames the status of a task at work keeps every task
where it was: one caught mid-generation by the deployment is still read as at
work afterwards, and the others keep their status.
"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("ai", "0026_usermemory_uuid_pk")]
AFTER = [("ai", "0027_aitask_status_running")]
STATUSES = ("pending", "processing", "completed", "failed")


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


class TaskStatusMigrationTests(TransactionTestCase):
    def setUp(self):
        old_apps = _migrate(BEFORE)
        owner = old_apps.get_model("auth", "User").objects.create(username="alice")
        task_model = old_apps.get_model("ai", "AITask")
        self.tasks = {
            status: task_model.objects.create(
                owner=owner, task_type="summarize", status=status
            ).pk
            for status in STATUSES
        }

    def tearDown(self):
        _migrate(_latest())

    def _statuses(self, task_model):
        stored = dict(task_model.objects.values_list("pk", "status"))
        return {was: stored[pk] for was, pk in self.tasks.items()}

    def test_a_task_at_work_reads_running(self):
        task_model = _migrate(AFTER).get_model("ai", "AITask")

        self.assertEqual(
            self._statuses(task_model),
            {
                "pending": "pending",
                "processing": "running",
                "completed": "completed",
                "failed": "failed",
            },
        )

    def test_reversing_puts_every_status_back(self):
        _migrate(AFTER)
        task_model = _migrate(BEFORE).get_model("ai", "AITask")

        self.assertEqual(self._statuses(task_model), {s: s for s in STATUSES})
