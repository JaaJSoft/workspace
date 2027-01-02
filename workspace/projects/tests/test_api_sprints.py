from datetime import UTC, date, datetime, timedelta
from unittest import mock

from django.core.cache import cache
from django.utils import timezone
from knox.models import AuthToken
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.common.tests.meanwhile import written_meanwhile
from workspace.projects.models import Project, Sprint, Task, TaskEvent
from workspace.projects.serializers import SprintCompleteSerializer, SprintSerializer
from workspace.projects.services.projects import create_project
from workspace.projects.services.sprints import (
    assign_tasks_to_sprint,
    complete_sprint,
    start_sprint,
)
from workspace.projects.services.tasks import create_task
from workspace.projects.views.sprints import SprintDetailView
from workspace.users.services.settings import set_setting

from .base import ProjectTestMixin


class ScrumProjectMixin(ProjectTestMixin):
    """ProjectTestMixin plus a scrum project sharing the same members."""

    def setUp(self):
        super().setUp()
        self.scrum = create_project(
            self.admin, name="Rocket", project_type=Project.Type.SCRUM
        )
        from workspace.projects.services.members import add_member

        add_member(self.scrum, self.member)
        self.backlog = self.scrum.statuses.get(name="Backlog")
        self.todo = self.scrum.statuses.get(name="To do")
        self.doing = self.scrum.statuses.get(name="In progress")
        self.done = self.scrum.statuses.get(name="Done")
        self.sprints_url = f"/api/v1/projects/{self.scrum.uuid}/sprints"
        self.sprint_url = "/api/v1/projects/sprints"


class SprintCrudApiTests(ScrumProjectMixin, APITestCase):
    def test_admin_creates_sprint(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            self.sprints_url,
            {"name": "Sprint 1", "goal": "Ship it", "start_date": "2026-09-01"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        sprint = self.scrum.sprints.get()
        self.assertEqual(sprint.name, "Sprint 1")
        self.assertEqual(sprint.state, Sprint.State.PLANNED)
        self.assertEqual(sprint.start_date, date(2026, 9, 1))

    def test_member_cannot_create_sprint(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.sprints_url, {"name": "Sprint 1"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_outsider_gets_404(self):
        self.client.force_authenticate(self.outsider)
        response = self.client.get(self.sprints_url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_member_lists_sprints_with_rollup(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        create_task(self.scrum, self.admin, title="a", sprint=sprint)
        create_task(self.scrum, self.admin, title="b", sprint=sprint, status=self.done)
        self.client.force_authenticate(self.member)
        response = self.client.get(self.sprints_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["name"], "Sprint 1")
        self.assertEqual(response.data[0]["task_count"], 2)
        self.assertEqual(response.data[0]["done_task_count"], 1)

    def test_duplicate_name_is_400(self):
        self.scrum.sprints.create(name="Sprint 1")
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            self.sprints_url, {"name": "Sprint 1"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_end_before_start_is_400(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            self.sprints_url,
            {
                "name": "Sprint 1",
                "start_date": "2026-09-15",
                "end_date": "2026-09-01",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_state_is_not_writable(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"{self.sprint_url}/{sprint.uuid}", {"state": "active"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        sprint.refresh_from_db()
        self.assertEqual(sprint.state, Sprint.State.PLANNED)

    def test_editing_a_sprint_keeps_a_completion_landed_meanwhile(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        validate = SprintSerializer.validate

        def validate_then_complete(serializer, attrs):
            complete_sprint(Sprint.objects.get(pk=sprint.pk))
            return validate(serializer, attrs)

        self.client.force_authenticate(self.admin)
        with mock.patch.object(SprintSerializer, "validate", validate_then_complete):
            response = self.client.patch(
                f"{self.sprint_url}/{sprint.uuid}", {"goal": "Ship"}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        sprint.refresh_from_db()
        self.assertEqual(sprint.goal, "Ship")
        self.assertEqual(sprint.state, Sprint.State.CLOSED)
        self.assertIsNotNone(sprint.closed_at)

    def test_editing_a_sprint_deleted_meanwhile_answers_like_an_absent_one(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        url = f"{self.sprint_url}/{sprint.uuid}"
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            SprintSerializer, lambda: Sprint.objects.filter(pk=sprint.pk).delete()
        ):
            deleted = self.client.patch(url, {"goal": "Ship"}, format="json")
        absent = self.client.patch(url, {"goal": "Ship"}, format="json")
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(deleted.content, absent.content)

    def test_delete_planned_sprint_keeps_tasks(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        task = create_task(self.scrum, self.admin, title="a", sprint=sprint)
        self.client.force_authenticate(self.admin)
        response = self.client.delete(f"{self.sprint_url}/{sprint.uuid}")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        task.refresh_from_db()
        self.assertIsNone(task.sprint)

    def test_delete_active_sprint_is_409(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        self.client.force_authenticate(self.admin)
        response = self.client.delete(f"{self.sprint_url}/{sprint.uuid}")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_delete_refuses_a_sprint_started_after_it_was_read(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        task = create_task(self.scrum, self.admin, title="a", sprint=sprint)
        read = SprintDetailView.get_object

        def read_then_start(view):
            loaded = read(view)
            if loaded.state == Sprint.State.PLANNED:
                start_sprint(Sprint.objects.get(pk=loaded.pk))
            return loaded

        self.client.force_authenticate(self.admin)
        with mock.patch.object(SprintDetailView, "get_object", read_then_start):
            response = self.client.delete(f"{self.sprint_url}/{sprint.uuid}")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["detail"], "The active sprint must be completed, not deleted."
        )
        task.refresh_from_db()
        self.assertEqual(task.sprint_id, sprint.pk)


class SprintLifecycleApiTests(ScrumProjectMixin, APITestCase):
    def test_start_moves_backlog_tasks_to_first_active_column(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        planned = create_task(self.scrum, self.admin, title="a", sprint=sprint)
        unplanned = create_task(self.scrum, self.admin, title="b")
        self.client.force_authenticate(self.admin)
        response = self.client.post(f"{self.sprint_url}/{sprint.uuid}/start")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["state"], "active")
        sprint.refresh_from_db()
        self.assertEqual(sprint.state, Sprint.State.ACTIVE)
        self.assertIsNotNone(sprint.start_date)
        planned.refresh_from_db()
        self.assertEqual(planned.status_id, self.todo.pk)
        unplanned.refresh_from_db()
        self.assertEqual(unplanned.status_id, self.backlog.pk)

    def test_start_requires_admin(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        self.client.force_authenticate(self.member)
        response = self.client.post(f"{self.sprint_url}/{sprint.uuid}/start")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_second_active_sprint_is_409(self):
        self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        sprint = self.scrum.sprints.create(name="Sprint 2")
        self.client.force_authenticate(self.admin)
        response = self.client.post(f"{self.sprint_url}/{sprint.uuid}/start")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_start_closed_sprint_is_409(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.CLOSED)
        self.client.force_authenticate(self.admin)
        response = self.client.post(f"{self.sprint_url}/{sprint.uuid}/start")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_complete_returns_unfinished_tasks_to_backlog(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        open_task = create_task(
            self.scrum, self.admin, title="open", sprint=sprint, status=self.doing
        )
        done_task = create_task(
            self.scrum, self.admin, title="done", sprint=sprint, status=self.done
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"{self.sprint_url}/{sprint.uuid}/complete", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        sprint.refresh_from_db()
        self.assertEqual(sprint.state, Sprint.State.CLOSED)
        self.assertIsNotNone(sprint.end_date)
        open_task.refresh_from_db()
        self.assertIsNone(open_task.sprint)
        self.assertEqual(open_task.status_id, self.backlog.pk)
        done_task.refresh_from_db()
        self.assertEqual(done_task.sprint_id, sprint.pk)
        self.assertEqual(done_task.status_id, self.done.pk)
        events = TaskEvent.objects.filter(task=open_task, type=TaskEvent.Type.SPRINT)
        self.assertTrue(events.filter(from_value="Sprint 1", to_value="").exists())

    def test_complete_carries_unfinished_tasks_to_next_sprint(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        next_sprint = self.scrum.sprints.create(name="Sprint 2")
        open_task = create_task(
            self.scrum, self.admin, title="open", sprint=sprint, status=self.doing
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"{self.sprint_url}/{sprint.uuid}/complete",
            {"move_to": str(next_sprint.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        open_task.refresh_from_db()
        self.assertEqual(open_task.sprint_id, next_sprint.pk)
        # Carried-over tasks resume where they stopped: the status stays.
        self.assertEqual(open_task.status_id, self.doing.pk)

    def test_complete_to_closed_sprint_is_409(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        closed = self.scrum.sprints.create(name="Sprint 0", state=Sprint.State.CLOSED)
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"{self.sprint_url}/{sprint.uuid}/complete",
            {"move_to": str(closed.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_starting_a_sprint_deleted_meanwhile_answers_like_an_absent_one(self):
        """Another admin deletes it after this request found it: the start
        answers the 404 a request sent now gets, never the copy it loaded."""
        # Another sprint running: the stale copy would earn a 409 instead.
        self.scrum.sprints.create(name="Sprint 0", state=Sprint.State.ACTIVE)
        sprint = self.scrum.sprints.create(name="Sprint 1")
        url = f"{self.sprint_url}/{sprint.uuid}/start"

        def delete_then_start(row, **kwargs):
            Sprint.objects.filter(pk=row.pk).delete()
            return start_sprint(row, **kwargs)

        self.client.force_authenticate(self.admin)
        with mock.patch(
            "workspace.projects.views.sprints.start_sprint", delete_then_start
        ):
            deleted = self.client.post(url)
        absent = self.client.post(url)
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(deleted.content, absent.content)

    def test_completing_a_sprint_deleted_meanwhile_answers_like_an_absent_one(self):
        sprint = self.scrum.sprints.create(name="Sprint 1", state=Sprint.State.ACTIVE)
        url = f"{self.sprint_url}/{sprint.uuid}/complete"
        self.client.force_authenticate(self.admin)
        with written_meanwhile(
            SprintCompleteSerializer,
            lambda: Sprint.objects.filter(pk=sprint.pk).delete(),
        ):
            deleted = self.client.post(url, {}, format="json")
        absent = self.client.post(url, {}, format="json")
        self.assertEqual(deleted.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(deleted.content, absent.content)

    def test_a_sprint_run_ahead_of_its_plan_can_still_be_renamed(self):
        sprint = self.scrum.sprints.create(
            name="Early", start_date=timezone.localdate() + timedelta(days=3)
        )
        url = f"{self.sprint_url}/{sprint.uuid}"
        self.client.force_authenticate(self.admin)
        for step in ("start", "complete"):
            response = self.client.post(f"{url}/{step}", format="json")
            self.assertEqual(response.status_code, status.HTTP_200_OK)
        response = self.client.patch(url, {"name": "Ahead"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_complete_planned_sprint_is_409(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"{self.sprint_url}/{sprint.uuid}/complete", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)


class SprintDatesTimezoneApiTests(ScrumProjectMixin, APITestCase):
    """A sprint starts and ends on the acting admin's day, also when a
    script drives it with a token."""

    # 05:00 on Feb 2 in Tokyo, still Feb 1 in UTC.
    NOW = datetime(2026, 2, 1, 20, 0, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        set_setting(self.admin, "core", "timezone", "Asia/Tokyo")
        _, token = AuthToken.objects.create(self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def tearDown(self):
        cache.clear()

    def test_start_and_complete_date_the_sprint_in_the_admin_zone(self):
        sprint = self.scrum.sprints.create(name="Sprint 1")
        with mock.patch("django.utils.timezone.now", return_value=self.NOW):
            started = self.client.post(f"{self.sprint_url}/{sprint.uuid}/start")
            completed = self.client.post(
                f"{self.sprint_url}/{sprint.uuid}/complete", {}, format="json"
            )
        self.assertEqual(started.status_code, status.HTTP_200_OK)
        self.assertEqual(completed.status_code, status.HTTP_200_OK)
        sprint.refresh_from_db()
        self.assertEqual(
            (sprint.start_date, sprint.end_date), (date(2026, 2, 2), date(2026, 2, 2))
        )


class AssignSprintApiTests(ScrumProjectMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.sprint = self.scrum.sprints.create(name="Sprint 1")
        self.t1 = create_task(self.scrum, self.admin, title="t1")
        self.t2 = create_task(self.scrum, self.admin, title="t2")
        self.url = f"/api/v1/projects/{self.scrum.uuid}/tasks/batch"

    def _plan(self, sprint, *tasks):
        return self.client.post(
            self.url,
            {
                "action": "set_sprint",
                "uuids": [str(task.uuid) for task in tasks],
                "data": {"sprint": str(sprint.uuid) if sprint else None},
            },
            format="json",
        )

    def test_member_assigns_selection_to_sprint(self):
        self.client.force_authenticate(self.member)
        response = self._plan(self.sprint, self.t1, self.t2)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [task["sprint"]["name"] for task in response.data], ["Sprint 1"] * 2
        )
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.sprint_id, self.sprint.pk)
        # Planning never touches the board status.
        self.assertEqual(self.t1.status_id, self.backlog.pk)
        event = TaskEvent.objects.get(task=self.t1, type=TaskEvent.Type.SPRINT)
        self.assertEqual(event.to_value, "Sprint 1")

    def test_null_sprint_clears_assignment(self):
        self.t1.sprint = self.sprint
        self.t1.save(update_fields=["sprint"])
        self.client.force_authenticate(self.member)
        response = self._plan(None, self.t1)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data[0]["sprint"])
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.sprint)

    def test_unknown_sprint_is_400(self):
        other = create_project(self.admin, name="Elsewhere")
        foreign = other.sprints.create(name="Sprint X")
        self.client.force_authenticate(self.member)
        response = self._plan(foreign, self.t1)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_a_closed_sprint_refuses_new_tasks(self):
        """The request is well formed and the sprint is the project's: its
        state is what refuses, and nothing the caller can rewrite fixes it."""
        self.sprint.state = Sprint.State.CLOSED
        self.sprint.save(update_fields=["state"])
        self.client.force_authenticate(self.member)
        response = self._plan(self.sprint, self.t1)
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("detail", response.data)
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.sprint)

    def test_planning_that_fails_after_its_first_write_keeps_nothing(self):
        """Planning into the running sprint writes the tasks' sprint, then
        pulls them onto the board: a failure there takes the sprint back."""
        self.sprint.state = Sprint.State.ACTIVE
        self.sprint.save(update_fields=["state"])
        self.client.force_authenticate(self.member)
        self.client.raise_request_exception = False
        with mock.patch(
            "workspace.projects.services.sprints.move_tasks",
            side_effect=RuntimeError("database is locked"),
        ):
            response = self._plan(self.sprint, self.t1)
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.sprint)
        self.assertFalse(
            TaskEvent.objects.filter(task=self.t1, type=TaskEvent.Type.SPRINT).exists()
        )

    def test_a_task_deleted_while_planning_into_the_running_sprint(self):
        """The task goes once the view resolved the lot: the lot is refused
        naming it, and the other task is not planned either."""
        self.sprint.state = Sprint.State.ACTIVE
        self.sprint.save(update_fields=["state"])
        real_assign = assign_tasks_to_sprint

        def delete_then_assign(project, sprint, uuids, **kwargs):
            Task.objects.filter(pk=self.t2.pk).delete()
            return real_assign(project, sprint, uuids, **kwargs)

        self.client.force_authenticate(self.member)
        with mock.patch(
            "workspace.projects.views.tasks.assign_tasks_to_sprint",
            delete_then_assign,
        ):
            response = self._plan(self.sprint, self.t1, self.t2)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(str(self.t2.uuid), response.data["uuids"][0])
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.sprint)
        self.assertEqual(self.t1.status_id, self.backlog.pk)


class ScrumBoardEntryApiTests(ScrumProjectMixin, APITestCase):
    """Tasks entering a board column of a scrum project join the running
    sprint - otherwise the sprint-filtered board would never show them."""

    def setUp(self):
        super().setUp()
        self.sprint = self.scrum.sprints.create(
            name="Sprint 1", state=Sprint.State.ACTIVE
        )

    def test_task_created_on_board_column_joins_active_sprint(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            f"/api/v1/projects/{self.scrum.uuid}/tasks",
            {"title": "On board", "status": str(self.todo.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["sprint"]["uuid"], str(self.sprint.uuid))

    def test_task_created_in_backlog_stays_unplanned(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            f"/api/v1/projects/{self.scrum.uuid}/tasks",
            {"title": "In backlog"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(response.data["sprint"])

    def test_bulk_move_to_board_joins_active_sprint(self):
        task = create_task(self.scrum, self.admin, title="t")
        self.client.force_authenticate(self.member)
        response = self.client.post(
            f"/api/v1/projects/{self.scrum.uuid}/tasks/batch",
            {
                "action": "move",
                "uuids": [str(task.uuid)],
                "data": {"status": str(self.todo.uuid)},
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        task.refresh_from_db()
        self.assertEqual(task.sprint_id, self.sprint.pk)

    def test_patch_status_onto_the_board_records_the_sprint_join_once(self):
        task = create_task(self.scrum, self.admin, title="t")
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"status": str(self.todo.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            list(
                TaskEvent.objects.filter(
                    task=task, type=TaskEvent.Type.SPRINT
                ).values_list("from_value", "to_value", "to_ref")
            ),
            [("", "Sprint 1", self.sprint.pk)],
        )

    def test_patch_sprint_and_status_records_the_chosen_sprint_once(self):
        planned = self.scrum.sprints.create(name="Sprint 2")
        task = create_task(self.scrum, self.admin, title="t")
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"sprint": str(planned.uuid), "status": str(self.todo.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            list(
                TaskEvent.objects.filter(
                    task=task, type=TaskEvent.Type.SPRINT
                ).values_list("from_value", "to_value", "to_ref")
            ),
            [("", "Sprint 2", planned.pk)],
        )

    def test_patch_clearing_the_sprint_onto_the_board_ends_on_the_join(self):
        planned = self.scrum.sprints.create(name="Sprint 2")
        task = create_task(self.scrum, self.admin, title="t", sprint=planned)
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"sprint": None, "status": str(self.todo.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        task.refresh_from_db()
        self.assertEqual(task.sprint_id, self.sprint.pk)
        self.assertEqual(
            list(
                TaskEvent.objects.filter(task=task, type=TaskEvent.Type.SPRINT)
                .order_by("created_at", "uuid")
                .values_list("from_value", "to_value")
            ),
            [("", "Sprint 2"), ("Sprint 2", ""), ("", "Sprint 1")],
        )

    def test_patch_sprint_records_event(self):
        task = create_task(self.scrum, self.admin, title="t")
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"sprint": str(self.sprint.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        event = TaskEvent.objects.get(task=task, type=TaskEvent.Type.SPRINT)
        self.assertEqual(event.to_value, "Sprint 1")

    def test_patch_rename_carries_the_event_snapshots_along(self):
        sprint = self.scrum.sprints.create(name="Renamable")
        other = self.scrum.sprints.create(name="Neighbour")
        task = create_task(self.scrum, self.admin, title="a", sprint=sprint)
        moved = create_task(self.scrum, self.admin, title="b", sprint=sprint)
        from workspace.projects.services.sprints import assign_tasks_to_sprint

        assign_tasks_to_sprint(self.scrum, other, [moved.uuid], actor=self.admin)
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"{self.sprint_url}/{sprint.uuid}", {"name": "Iteration 1"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        events = TaskEvent.objects.filter(type=TaskEvent.Type.SPRINT)
        self.assertEqual(
            events.filter(task=task).values_list("to_value", flat=True).get(),
            "Iteration 1",
        )
        self.assertEqual(
            sorted(events.filter(task=moved).values_list("from_value", "to_value")),
            [("", "Iteration 1"), ("Iteration 1", "Neighbour")],
        )

    def test_a_rename_whose_snapshots_cannot_be_rewritten_does_not_land(self):
        sprint = self.scrum.sprints.create(name="Renamable")
        self.client.force_authenticate(self.admin)
        with (
            mock.patch(
                "workspace.projects.services.sprints.propagate_sprint_rename",
                side_effect=RuntimeError("snapshots"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.patch(
                f"{self.sprint_url}/{sprint.uuid}",
                {"name": "Iteration 1"},
                format="json",
            )
        sprint.refresh_from_db()
        # Or a retry would find the name already changed and skip the rewrite.
        self.assertEqual(sprint.name, "Renamable")

    def test_patch_without_a_rename_leaves_the_snapshots_alone(self):
        sprint = self.scrum.sprints.create(name="Renamable")
        create_task(self.scrum, self.admin, title="a", sprint=sprint)
        self.client.force_authenticate(self.admin)
        self.client.patch(
            f"{self.sprint_url}/{sprint.uuid}", {"goal": "Ship"}, format="json"
        )
        event = TaskEvent.objects.get(type=TaskEvent.Type.SPRINT)
        self.assertEqual(event.to_value, "Renamable")

    def test_patch_to_closed_sprint_is_400(self):
        closed = self.scrum.sprints.create(name="Sprint 0", state=Sprint.State.CLOSED)
        task = create_task(self.scrum, self.admin, title="t")
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}",
            {"sprint": str(closed.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class ProjectTypeApiTests(ScrumProjectMixin, APITestCase):
    def test_create_scrum_project(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            "/api/v1/projects",
            {"name": "Iterations", "type": "scrum"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["type"], "scrum")
        project = Project.objects.get(uuid=response.data["uuid"])
        self.assertEqual(project.type, Project.Type.SCRUM)
        # Scrum projects reuse the default columns.
        self.assertEqual(project.statuses.count(), 4)

    def test_create_defaults_to_kanban(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            "/api/v1/projects", {"name": "Plain"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["type"], "kanban")

    def test_create_personal_type_is_400(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            "/api/v1/projects",
            {"name": "Mine", "type": "personal"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_type_cannot_change(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"/api/v1/projects/{self.project.uuid}",
            {"type": "scrum"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class SprintActionsApiTests(ScrumProjectMixin, APITestCase):
    def _actions(self, user, project):
        self.client.force_authenticate(user)
        response = self.client.post(
            "/api/v1/projects/available-actions",
            {"uuids": [str(project.uuid)]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return [a["id"] for a in response.data[str(project.uuid)]]

    def test_manage_sprints_for_scrum_admin_only(self):
        self.assertIn("manage_sprints", self._actions(self.admin, self.scrum))
        self.assertNotIn("manage_sprints", self._actions(self.member, self.scrum))
        self.assertNotIn("manage_sprints", self._actions(self.admin, self.project))
