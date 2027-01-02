from datetime import UTC, datetime
from unittest import mock

from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase

from workspace.notifications.models import Notification
from workspace.projects.models import Project, Sprint, Task, TaskEvent, TaskStatus
from workspace.projects.services.projects import create_project
from workspace.projects.services.statuses import (
    LastCategoryStatusError,
    StatusTargetError,
    create_status,
    delete_status,
    reorder_statuses,
)
from workspace.projects.services.tasks import create_task
from workspace.projects.services.watchers import set_watch_state

from .base import ProjectTestMixin


class CreateStatusTests(ProjectTestMixin, TestCase):
    def test_appends_at_end_of_list(self):
        # Default project ships 4 statuses at positions 0..3.
        status = create_status(
            self.project, name="Review", category=TaskStatus.Category.ACTIVE
        )
        self.assertEqual(status.position, 4)
        self.assertEqual(status.project, self.project)
        self.assertEqual(status.color, "")

    def test_stores_color(self):
        status = create_status(
            self.project,
            name="Review",
            category=TaskStatus.Category.ACTIVE,
            color="#22c55e",
        )
        self.assertEqual(status.color, "#22c55e")

    def test_locks_the_project_before_reading_the_last_position(self):
        """Two concurrent creates would read the same Max(position) and share
        a position on PostgreSQL: the project row serializes them."""
        steps = []
        real_select_for_update = QuerySet.select_for_update

        def select_for_update(queryset, *args, **kwargs):
            steps.append(f"lock {queryset.model.__name__}")
            return real_select_for_update(queryset, *args, **kwargs)

        def record_max(execute, sql, params, many, context):
            if "MAX(" in sql and TaskStatus._meta.db_table in sql:
                steps.append("read max")
            return execute(sql, params, many, context)

        with (
            mock.patch.object(QuerySet, "select_for_update", select_for_update),
            connection.execute_wrapper(record_max),
        ):
            create_status(
                self.project, name="Review", category=TaskStatus.Category.ACTIVE
            )
        self.assertEqual(steps, ["lock Project", "read max"])


class ReorderStatusesTests(ProjectTestMixin, TestCase):
    def _names_in_order(self):
        return list(
            self.project.statuses.order_by("position", "created_at").values_list(
                "name", flat=True
            )
        )

    def test_applies_full_order(self):
        statuses = {s.name: s for s in self.project.statuses.all()}
        reorder_statuses(
            self.project,
            [
                statuses["Done"].uuid,
                statuses["In progress"].uuid,
                statuses["To do"].uuid,
                statuses["Backlog"].uuid,
            ],
        )
        self.assertEqual(
            self._names_in_order(), ["Done", "In progress", "To do", "Backlog"]
        )

    def test_is_idempotent(self):
        statuses = {s.name: s for s in self.project.statuses.all()}
        order = [
            statuses["Done"].uuid,
            statuses["In progress"].uuid,
            statuses["To do"].uuid,
            statuses["Backlog"].uuid,
        ]
        reorder_statuses(self.project, order)
        reorder_statuses(self.project, order)
        self.assertEqual(
            self._names_in_order(), ["Done", "In progress", "To do", "Backlog"]
        )

    def test_unlisted_statuses_keep_relative_order_after_listed(self):
        statuses = {s.name: s for s in self.project.statuses.all()}
        reorder_statuses(self.project, [statuses["Done"].uuid])
        self.assertEqual(
            self._names_in_order(), ["Done", "Backlog", "To do", "In progress"]
        )

    def test_unknown_uuids_are_skipped(self):
        import uuid as uuid_module

        statuses = {s.name: s for s in self.project.statuses.all()}
        reorder_statuses(self.project, [uuid_module.uuid4(), statuses["Done"].uuid])
        self.assertEqual(self._names_in_order()[0], "Done")


class DeleteStatusTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.backlog = self.project.statuses.get(name="Backlog")
        self.todo = self.project.statuses.get(name="To do")
        self.in_progress = self.project.statuses.get(name="In progress")
        self.done = self.project.statuses.get(name="Done")

    def test_refuses_last_column_of_category(self):
        with self.assertRaises(LastCategoryStatusError):
            delete_status(self.backlog)
        self.assertTrue(self.project.statuses.filter(pk=self.backlog.pk).exists())

    def test_empty_column_deletes_without_target(self):
        delete_status(self.todo)
        self.assertFalse(self.project.statuses.filter(pk=self.todo.pk).exists())

    def test_tasks_without_target_refused(self):
        create_task(self.project, self.admin, title="A", status=self.todo)
        with self.assertRaises(StatusTargetError):
            delete_status(self.todo)

    def test_target_must_differ_from_deleted(self):
        create_task(self.project, self.admin, title="A", status=self.todo)
        with self.assertRaises(StatusTargetError):
            delete_status(self.todo, move_to=self.todo)

    def test_target_must_belong_to_same_project(self):
        other = create_project(self.admin, name="Other")
        other_todo = other.statuses.get(name="To do")
        create_task(self.project, self.admin, title="A", status=self.todo)
        with self.assertRaises(StatusTargetError):
            delete_status(self.todo, move_to=other_todo)

    def test_target_deleted_since_it_was_read_is_refused(self):
        review = create_status(
            self.project, name="Review", category=TaskStatus.Category.ACTIVE
        )
        task = create_task(self.project, self.admin, title="A", status=self.todo)
        TaskStatus.objects.filter(pk=review.pk).delete()
        with self.assertRaises(StatusTargetError):
            delete_status(self.todo, move_to=review)
        task.refresh_from_db()
        self.assertEqual(task.status, self.todo)

    def test_tells_the_watchers_of_the_tasks_it_moves(self):
        for target, words in ((self.in_progress, "moved"), (self.done, "completed")):
            with self.subTest(target.name):
                Notification.objects.all().delete()
                column = create_status(
                    self.project, name="Review", category=TaskStatus.Category.ACTIVE
                )
                task = create_task(self.project, self.admin, title="A", status=column)
                set_watch_state(task, self.member, muted=False)
                delete_status(column, move_to=target, actor=self.admin)
                told = Notification.objects.get(recipient=self.member)
                self.assertEqual(told.task, task)
                self.assertEqual(told.stream, "status")
                self.assertIsNone(told.read_at)
                self.assertIn(words, told.title)

    def test_moving_into_done_settles_the_due_reminders(self):
        task = create_task(self.project, self.admin, title="A", status=self.todo)
        reminder = Notification.objects.create(
            recipient=self.member,
            origin="projects",
            icon="i",
            title="Due today",
            task=task,
            stream="reminder",
        )
        delete_status(self.todo, move_to=self.done, actor=self.admin)
        reminder.refresh_from_db()
        self.assertIsNotNone(reminder.read_at)

    def test_moves_tasks_to_end_of_target(self):
        existing = create_task(
            self.project, self.admin, title="Existing", status=self.in_progress
        )
        a = create_task(self.project, self.admin, title="A", status=self.todo)
        b = create_task(self.project, self.admin, title="B", status=self.todo)
        delete_status(self.todo, move_to=self.in_progress, actor=self.admin)
        a.refresh_from_db()
        b.refresh_from_db()
        existing.refresh_from_db()
        self.assertEqual(a.status, self.in_progress)
        self.assertEqual(b.status, self.in_progress)
        self.assertLess(existing.position, a.position)
        self.assertLess(a.position, b.position)

    def test_moving_into_done_sets_completed_at(self):
        task = create_task(self.project, self.admin, title="A", status=self.todo)
        self.assertIsNone(task.completed_at)
        delete_status(self.todo, move_to=self.done, actor=self.admin)
        task.refresh_from_db()
        self.assertIsNotNone(task.completed_at)

    def test_moving_out_of_done_clears_completed_at(self):
        second_done = create_status(
            self.project, name="Archived done", category=TaskStatus.Category.DONE
        )
        task = create_task(self.project, self.admin, title="A", status=second_done)
        self.assertIsNotNone(task.completed_at)
        delete_status(second_done, move_to=self.todo, actor=self.admin)
        task.refresh_from_db()
        self.assertIsNone(task.completed_at)

    def test_moving_between_done_columns_keeps_the_first_stamp(self):
        first_completion = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
        second_done = create_status(
            self.project, name="Archived done", category=TaskStatus.Category.DONE
        )
        task = create_task(self.project, self.admin, title="A", status=second_done)
        Task.objects.filter(pk=task.pk).update(completed_at=first_completion)
        delete_status(second_done, move_to=self.done, actor=self.admin)
        task.refresh_from_db()
        self.assertEqual(task.status, self.done)
        self.assertEqual(task.completed_at, first_completion)

    def test_records_move_events_with_name_snapshots(self):
        create_task(self.project, self.admin, title="A", status=self.todo)
        delete_status(self.todo, move_to=self.done, actor=self.admin)
        event = self.project.task_events.filter(type=TaskEvent.Type.COMPLETED).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.from_status, "To do")
        self.assertEqual(event.to_status, "Done")
        self.assertEqual(event.actor, self.admin)


class DeleteScrumStatusTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scrum = create_project(
            self.admin, name="Rocket", project_type=Project.Type.SCRUM
        )
        self.backlog = self.scrum.statuses.get(name="Backlog")
        self.todo = self.scrum.statuses.get(name="To do")
        self.icebox = create_status(
            self.scrum, name="Icebox", category=TaskStatus.Category.BACKLOG
        )
        self.running = self.scrum.sprints.create(
            name="Sprint 1", state=Sprint.State.ACTIVE
        )
        self.planned = self.scrum.sprints.create(name="Sprint 2")

    def test_tasks_sent_to_the_board_join_the_running_sprint(self):
        for left in (None, self.planned):
            create_task(
                self.scrum, self.admin, title="A", status=self.icebox, sprint=left
            )
        delete_status(self.icebox, move_to=self.todo, actor=self.admin)
        tasks = self.scrum.tasks.order_by("position")
        self.assertEqual([t.status for t in tasks], [self.todo] * 2)
        self.assertEqual([t.sprint for t in tasks], [self.running] * 2)
        joined = self.scrum.task_events.filter(
            type=TaskEvent.Type.SPRINT, to_ref=self.running.pk
        )
        self.assertCountEqual(
            joined.values_list("from_ref", flat=True), [None, self.planned.pk]
        )

    def test_tasks_staying_in_the_backlog_keep_their_sprint(self):
        task = create_task(
            self.scrum,
            self.admin,
            title="A",
            status=self.icebox,
            sprint=self.planned,
        )
        delete_status(self.icebox, move_to=self.backlog, actor=self.admin)
        task.refresh_from_db()
        self.assertEqual(task.status, self.backlog)
        self.assertEqual(task.sprint, self.planned)

    def test_locks_the_sprints_before_the_columns(self):
        """In the order complete_sprint takes them: each would otherwise hold
        what the other waits for on PostgreSQL. ``no_key`` lets a task move
        meanwhile, whose foreign key only reads the sprint's identifier."""
        locks = []
        real_select_for_update = QuerySet.select_for_update

        def select_for_update(queryset, *args, **kwargs):
            locks.append((queryset.model, kwargs.get("no_key", False)))
            return real_select_for_update(queryset, *args, **kwargs)

        create_task(self.scrum, self.admin, title="A", status=self.icebox)
        with mock.patch.object(QuerySet, "select_for_update", select_for_update):
            delete_status(self.icebox, move_to=self.todo, actor=self.admin)
        self.assertEqual(locks, [(Sprint, True), (TaskStatus, False), (Task, False)])
