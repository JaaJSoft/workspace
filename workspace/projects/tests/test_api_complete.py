import uuid
from unittest import mock

from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.projects.models import Project, TaskEvent, TaskStatus
from workspace.projects.services.projects import create_project
from workspace.projects.services.sprints import create_sprint, start_sprint
from workspace.projects.services.tasks import (
    change_task_status,
    create_task,
    first_done_status,
)

from .base import ProjectTestMixin
from .test_sse_provider import announced


class CompleteTaskApiTests(ProjectTestMixin, APITestCase):
    def setUp(self):
        cache.clear()
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.task = create_task(
            self.project, self.admin, title="Ship it", status=self.todo
        )

    def tearDown(self):
        cache.clear()

    def _complete(self, user, task=None):
        self.client.force_authenticate(user)
        task_uuid = getattr(task or self.task, "uuid", task)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f"/api/v1/projects/tasks/{task_uuid}/complete")

    def _add_done_column(self, name, position):
        return TaskStatus.objects.create(
            project=self.project,
            name=name,
            category=TaskStatus.Category.DONE,
            position=position,
        )

    def test_member_completes_a_task_into_the_done_column(self):
        response = self._complete(self.member)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"]["uuid"], str(self.done.uuid))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.done)
        self.assertIsNotNone(self.task.completed_at)

    def test_completion_is_recorded_in_the_history(self):
        self._complete(self.member)

        event = self.task.events.get(type=TaskEvent.Type.COMPLETED)
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.to_status, self.done.name)

    def test_completion_is_announced_once(self):
        self._complete(self.member)

        self.assertEqual(
            [
                kind
                for kind, data in announced(self.admin)
                if kind.startswith("projects.task.")
            ],
            ["projects.task.updated"],
        )

    def test_the_first_done_column_by_position_is_the_one(self):
        self.done.position = 10
        self.done.save(update_fields=["position"])
        released = self._add_done_column("Released", 5)

        response = self._complete(self.member)

        self.assertEqual(response.data["status"]["uuid"], str(released.uuid))

    def test_a_task_already_done_stays_in_its_column_and_answers_nothing(self):
        shipped = self._add_done_column("Shipped", 10)
        task = create_task(self.project, self.admin, title="Gone out", status=shipped)

        response = self._complete(self.member, task)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(response.content, b"")
        task.refresh_from_db()
        self.assertEqual(task.status, shipped)
        self.assertFalse(task.events.filter(type=TaskEvent.Type.COMPLETED).exists())

    def test_a_task_already_done_is_not_announced_again(self):
        self._complete(self.member)
        events = len(announced(self.admin))

        response = self._complete(self.member)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(len(announced(self.admin)), events)

    def test_a_task_done_by_another_writer_meanwhile_stays_in_its_column(self):
        shipped = self._add_done_column("Shipped", 10)

        def after_the_request_read_the_task(project):
            change_task_status(
                self.project.tasks.get(pk=self.task.pk), shipped, actor=self.admin
            )
            return first_done_status(project)

        with mock.patch(
            "workspace.projects.services.tasks.first_done_status",
            after_the_request_read_the_task,
        ):
            response = self._complete(self.member)

        self.task.refresh_from_db()
        self.assertEqual(self.task.status, shipped)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

    def test_a_project_without_a_done_column_refuses_it(self):
        self.done.category = TaskStatus.Category.ACTIVE
        self.done.save(update_fields=["category"])

        response = self._complete(self.member)

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("detail", response.data)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)

    def test_an_archived_project_refuses_it(self):
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])

        response = self._complete(self.member)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)

    def test_a_task_out_of_reach_answers_like_an_unknown_one(self):
        hidden = self._complete(self.outsider)
        unknown = self._complete(self.outsider, uuid.uuid4())

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)

    def test_undo_puts_the_task_back_with_its_sprint(self):
        scrum = create_project(
            self.admin, name="Scrum", project_type=Project.Type.SCRUM
        )
        backlog = scrum.statuses.get(category=TaskStatus.Category.BACKLOG)
        sprint = create_sprint(scrum, actor=self.admin, name="Sprint 1")
        start_sprint(sprint, actor=self.admin)
        task = create_task(scrum, self.admin, title="Pool task", status=backlog)

        completed = self._complete(self.admin, task)
        self.assertEqual(completed.data["sprint"]["uuid"], str(sprint.uuid))

        undone = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"status": str(backlog.uuid), "sprint": None},
            format="json",
        )

        self.assertEqual(undone.status_code, status.HTTP_200_OK)
        task.refresh_from_db()
        self.assertEqual(task.status, backlog)
        self.assertIsNone(task.sprint)
        self.assertIsNone(task.completed_at)
