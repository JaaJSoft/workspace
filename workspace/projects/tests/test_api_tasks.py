import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.common.search import fts5_available
from workspace.projects.models import Task, TaskEvent, TaskStatus
from workspace.projects.services.projects import create_project
from workspace.projects.services.statuses import create_status
from workspace.projects.services.tasks import create_task
from workspace.projects.views import tasks as tasks_views
from workspace.users.services.settings import set_setting

from .base import ProjectTestMixin


class TaskApiMixin(ProjectTestMixin):
    def setUp(self):
        super().setUp()
        self.backlog = self.project.statuses.get(name="Backlog")
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.tasks_url = f"/api/v1/projects/{self.project.uuid}/tasks"


class TaskListCreateTests(TaskApiMixin, APITestCase):
    def test_member_creates_task_defaulting_to_backlog(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(self.tasks_url, {"title": "Ship it"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            response.data["status"],
            {
                "uuid": str(self.backlog.uuid),
                "name": self.backlog.name,
                "category": "backlog",
                "color": self.backlog.color,
            },
        )

    def test_create_with_assignee_and_label(self):
        label = self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.tasks_url,
            {
                "title": "Fix",
                "status": str(self.todo.uuid),
                "assignees": [str(self.admin.pk)],
                "labels": [str(label.uuid)],
                "priority": "high",
                "due_date": "2026-08-01",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        task = Task.objects.get(uuid=response.data["uuid"])
        self.assertEqual(list(task.assignees.all()), [self.admin])
        self.assertEqual(task.status, self.todo)

    def test_assignee_must_be_project_member(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.tasks_url,
            {"title": "Fix", "assignees": [str(self.outsider.pk)]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_status_from_another_project_rejected(self):
        from workspace.projects.services.projects import create_project

        other = create_project(self.admin, name="Other")
        foreign_status = other.statuses.first()
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.tasks_url,
            {"title": "Fix", "status": str(foreign_status.uuid)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_filters(self):
        t1 = create_task(self.project, self.admin, title="alpha")
        create_task(self.project, self.admin, title="beta", status=self.todo)
        t1.assignees.add(self.member)
        self.client.force_authenticate(self.member)

        response = self.client.get(self.tasks_url, {"status": str(self.todo.uuid)})
        self.assertEqual([t["title"] for t in response.data], ["beta"])

        response = self.client.get(self.tasks_url, {"assignee": str(self.member.pk)})
        self.assertEqual([t["title"] for t in response.data], ["alpha"])

        response = self.client.get(self.tasks_url, {"q": "alpha"})
        self.assertEqual([t["title"] for t in response.data], ["alpha"])

    def test_task_search_matches_description(self):
        # `?q=` must also match words that appear only in the description,
        # not just in the title.
        task = create_task(self.project, self.admin, title="Quarterly review")
        task.description = "prepare the pelican slides"
        task.save(update_fields=["description"])
        self.client.force_authenticate(self.member)
        response = self.client.get(self.tasks_url, {"q": "pelican"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn(str(task.uuid), [t["uuid"] for t in response.data])

    def test_malformed_filter_uuid_is_400(self):
        self.client.force_authenticate(self.member)
        response = self.client.get(self.tasks_url, {"status": "not-a-uuid"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_archived_project_rejects_creation(self):
        from django.utils import timezone

        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.client.force_authenticate(self.member)
        response = self.client.post(self.tasks_url, {"title": "Nope"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class TaskListFilteringTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.bug = self.project.labels.create(name="bug", color="#ff0000")
        self.ui = self.project.labels.create(name="ui", color="#00ff00")
        self.alpha = create_task(
            self.project,
            self.admin,
            title="alpha",
            priority="high",
            due_date=date(2026, 8, 10),
            assignees=[self.member],
            labels=[self.bug],
        )
        self.beta = create_task(
            self.project,
            self.member,
            title="beta",
            status=self.todo,
            priority="low",
            due_date=date(2026, 8, 20),
            labels=[self.ui],
        )
        self.gamma = create_task(
            self.project,
            self.admin,
            title="gamma",
            status=self.done,
            priority="urgent",
        )
        self.client.force_authenticate(self.member)

    def _titles(self, params):
        response = self.client.get(self.tasks_url, params)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return [t["title"] for t in response.data]

    def test_multi_value_status_ors_the_columns(self):
        titles = self._titles({"status": [str(self.todo.uuid), str(self.done.uuid)]})
        self.assertEqual(sorted(titles), ["beta", "gamma"])

    def test_multi_value_label_ors_without_duplicating_rows(self):
        self.alpha.labels.add(self.ui)
        titles = self._titles({"label": [str(self.bug.uuid), str(self.ui.uuid)]})
        self.assertEqual(sorted(titles), ["alpha", "beta"])

    def test_assignee_none_matches_unassigned_tasks(self):
        titles = self._titles({"assignee": "none"})
        self.assertEqual(sorted(titles), ["beta", "gamma"])

    def test_assignee_mixes_ids_and_none(self):
        titles = self._titles({"assignee": [str(self.member.pk), "none"]})
        self.assertEqual(sorted(titles), ["alpha", "beta", "gamma"])

    def test_priority_filter(self):
        self.assertEqual(self._titles({"priority": "high"}), ["alpha"])
        response = self.client.get(self.tasks_url, {"priority": "blocker"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_due_date_range_bounds_are_inclusive(self):
        self.assertEqual(self._titles({"due_before": "2026-08-10"}), ["alpha"])
        self.assertEqual(self._titles({"due_after": "2026-08-20"}), ["beta"])
        self.assertEqual(
            sorted(
                self._titles({"due_after": "2026-08-10", "due_before": "2026-08-20"})
            ),
            ["alpha", "beta"],
        )

    def test_malformed_and_impossible_dates_are_400(self):
        for value in ("not-a-date", "2026-13-01"):
            response = self.client.get(self.tasks_url, {"due_before": value})
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_created_by_filter(self):
        self.assertEqual(self._titles({"created_by": str(self.member.pk)}), ["beta"])
        response = self.client.get(self.tasks_url, {"created_by": "abc"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_completed_filter_follows_the_status_category(self):
        self.assertEqual(self._titles({"completed": "true"}), ["gamma"])
        self.assertEqual(
            sorted(self._titles({"completed": "false"})), ["alpha", "beta"]
        )
        response = self.client.get(self.tasks_url, {"completed": "maybe"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(response.data), ["completed"])

    def test_filters_compose(self):
        titles = self._titles({"assignee": "none", "priority": "low"})
        self.assertEqual(titles, ["beta"])


class TaskListOrderingTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.low = create_task(self.project, self.admin, title="low", priority="low")
        self.urgent = create_task(
            self.project,
            self.admin,
            title="urgent",
            priority="urgent",
            due_date=date(2026, 8, 20),
        )
        self.medium = create_task(
            self.project,
            self.admin,
            title="medium",
            priority="medium",
            due_date=date(2026, 8, 10),
        )
        self.client.force_authenticate(self.member)

    def _titles(self, params):
        response = self.client.get(self.tasks_url, params)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return [t["title"] for t in response.data]

    def test_priority_ordering_puts_most_important_first(self):
        self.assertEqual(
            self._titles({"ordering": "priority"}), ["urgent", "medium", "low"]
        )
        self.assertEqual(
            self._titles({"ordering": "-priority"}), ["low", "medium", "urgent"]
        )

    def test_due_date_ordering_sorts_tasks_without_a_due_date_last(self):
        self.assertEqual(
            self._titles({"ordering": "due_date"}), ["medium", "urgent", "low"]
        )
        self.assertEqual(
            self._titles({"ordering": "-due_date"}), ["urgent", "medium", "low"]
        )

    def test_created_at_ordering(self):
        self.assertEqual(
            self._titles({"ordering": "-created_at"}), ["medium", "urgent", "low"]
        )

    def test_unknown_ordering_field_is_400(self):
        response = self.client.get(self.tasks_url, {"ordering": "title"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_ordering_composes_with_filters_and_pagination(self):
        response = self.client.get(
            self.tasks_url,
            {"ordering": "priority", "completed": "false", "limit": "2"},
        )
        self.assertEqual([t["title"] for t in response.data], ["urgent", "medium"])
        self.assertEqual(response.headers["X-Has-More"], "true")


class TaskSearchOrderTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        if not fts5_available():
            self.skipTest("FTS unavailable")
        self.named = create_task(self.project, self.admin, title="Kickoff")
        self.close = create_task(self.project, self.admin, title="release 1 release 1")
        self.loose = create_task(
            self.project,
            self.admin,
            title="release 1 notes, a long title where the number is one word of many",
        )
        # The closer match is the older one: sorted by date it would come last.
        Task.objects.filter(pk=self.close.pk).update(
            created_at=datetime(2026, 1, 1, tzinfo=UTC)
        )
        Task.objects.filter(pk=self.loose.pk).update(
            created_at=datetime(2026, 2, 1, tzinfo=UTC)
        )
        self.client.force_authenticate(self.member)

    def test_a_reference_comes_first_then_the_text_matches_by_relevance(self):
        for url in (self.tasks_url, "/api/v1/projects/tasks"):
            with self.subTest(url=url):
                response = self.client.get(url, {"q": "1"})
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(
                    [t["uuid"] for t in response.data],
                    [str(self.named.uuid), str(self.close.uuid), str(self.loose.uuid)],
                )

    def test_a_text_query_orders_by_relevance(self):
        response = self.client.get(self.tasks_url, {"q": "release"})
        self.assertEqual(
            [t["uuid"] for t in response.data],
            [str(self.close.uuid), str(self.loose.uuid)],
        )


class TaskListPaginationTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        for i in range(5):
            create_task(self.project, self.admin, title=f"task {i}")
        self.client.force_authenticate(self.member)

    def test_without_limit_a_bare_array_page_is_returned(self):
        response = self.client.get(self.tasks_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsInstance(response.data, list)
        self.assertEqual(len(response.data), 5)
        self.assertEqual(response.headers["X-Has-More"], "false")

    def test_without_limit_the_page_holds_fifty(self):
        backlog = self.project.statuses.get(name="Backlog")
        Task.objects.bulk_create(
            Task(
                project=self.project,
                status=backlog,
                title=f"bulk {i}",
                number=1000 + i,
                position=100 + i,
                created_by=self.admin,
            )
            for i in range(50)
        )
        response = self.client.get(self.tasks_url)
        self.assertEqual(len(response.data), 50)
        self.assertEqual(response.headers["X-Has-More"], "true")

    def test_limit_returns_a_bare_array_page_with_has_more_header(self):
        response = self.client.get(self.tasks_url, {"limit": "2"})
        self.assertIsInstance(response.data, list)
        self.assertEqual([t["title"] for t in response.data], ["task 0", "task 1"])
        self.assertEqual(response.headers["X-Has-More"], "true")

    def test_offset_pages_through_to_the_end(self):
        response = self.client.get(self.tasks_url, {"limit": "2", "offset": "4"})
        self.assertEqual([t["title"] for t in response.data], ["task 4"])
        self.assertEqual(response.headers["X-Has-More"], "false")

    def test_exact_boundary_does_not_claim_more(self):
        response = self.client.get(self.tasks_url, {"limit": "5"})
        self.assertEqual(len(response.data), 5)
        self.assertEqual(response.headers["X-Has-More"], "false")

    def test_pagination_composes_with_filters(self):
        response = self.client.get(
            self.tasks_url, {"status": str(self.backlog.uuid), "limit": "3"}
        )
        self.assertEqual(len(response.data), 3)
        self.assertEqual(response.headers["X-Has-More"], "true")


class TaskDetailTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="t")
        self.detail_url = f"/api/v1/projects/tasks/{self.task.uuid}"

    def test_member_updates_fields(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.detail_url, {"title": "renamed", "priority": "urgent"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "renamed")

    def test_a_patch_that_fails_halfway_writes_nothing(self):
        """The fields and the move are one change: a move that fails, on a
        column deleted meanwhile, leaves the title the task had."""
        self.client.force_authenticate(self.member)
        self.client.raise_request_exception = False
        with mock.patch(
            "workspace.projects.services.tasks._move_to_column",
            side_effect=TaskStatus.DoesNotExist,
        ):
            response = self.client.patch(
                self.detail_url,
                {"title": "renamed", "status": str(self.done.uuid)},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "t")

    def test_a_patch_moving_the_task_locks_the_column_before_the_task(self):
        """Every writer takes a column's lock before a task's (a reorder
        does): the other order deadlocks with it on PostgreSQL."""
        from django.db import connection
        from django.db.models import QuerySet

        steps = []
        real_select_for_update = QuerySet.select_for_update

        def select_for_update(queryset, *args, **kwargs):
            steps.append(f"lock {queryset.model.__name__}")
            return real_select_for_update(queryset, *args, **kwargs)

        def record_task_updates(execute, sql, params, many, context):
            if sql.startswith(f'UPDATE "{Task._meta.db_table}"'):
                steps.append("update Task")
            return execute(sql, params, many, context)

        self.client.force_authenticate(self.member)
        with (
            mock.patch.object(QuerySet, "select_for_update", select_for_update),
            connection.execute_wrapper(record_task_updates),
        ):
            response = self.client.patch(
                self.detail_url,
                {"title": "renamed", "status": str(self.done.uuid)},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertLess(steps.index("lock TaskStatus"), steps.index("update Task"))

    def test_patching_status_to_done_sets_completed_at(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.detail_url, {"status": str(self.done.uuid)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.task.refresh_from_db()
        self.assertIsNotNone(self.task.completed_at)

    def _completed_at(self, when):
        Task.objects.filter(pk=self.task.pk).update(status=self.done, completed_at=when)

    def test_patching_between_done_columns_keeps_the_first_stamp(self):
        first_completion = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
        shipped = create_status(
            self.project, name="Shipped", category=TaskStatus.Category.DONE
        )
        self._completed_at(first_completion)
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.detail_url, {"status": str(shipped.uuid)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, shipped)
        self.assertEqual(self.task.completed_at, first_completion)

    def test_patching_out_of_done_clears_completed_at(self):
        self._completed_at(timezone.now())
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.detail_url, {"status": str(self.todo.uuid)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["completed_at"])
        self.task.refresh_from_db()
        self.assertIsNone(self.task.completed_at)

    def test_member_deletes_task(self):
        self.client.force_authenticate(self.member)
        response = self.client.delete(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Task.objects.filter(uuid=self.task.uuid).exists())

    def test_outsider_gets_404(self):
        self.client.force_authenticate(self.outsider)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_payload_includes_number_and_reference(self):
        self.client.force_authenticate(self.admin)
        resp = self.client.get(self.detail_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["number"], self.task.number)
        self.assertEqual(
            resp.data["reference"], f"{self.project.key}-{self.task.number}"
        )


class TaskPatchCompletionTests(TaskApiMixin, APITestCase):
    """A PATCH loads the task when the request begins and writes it when it
    ends. Whatever another writer did to the row in between - completing the
    task, stamping it - must survive, and the status must never land without
    the stamp that goes with it."""

    FIRST_COMPLETION = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.shipped = create_status(
            self.project, name="Shipped", category=TaskStatus.Category.DONE
        )
        self.task = create_task(self.project, self.admin, title="t", status=self.todo)
        self.detail_url = f"/api/v1/projects/tasks/{self.task.uuid}"
        self.client.force_authenticate(self.member)

    def _while_the_request_runs(self, concurrent_write):
        """Run *concurrent_write* after the view loaded the task, before it
        writes anything back."""
        from workspace.projects.services.tasks import has_field_updates

        def interleaved(task, validated_data):
            concurrent_write()
            return has_field_updates(task, validated_data)

        return mock.patch(
            "workspace.projects.services.tasks.has_field_updates",
            side_effect=interleaved,
        )

    def _complete_elsewhere(self):
        Task.objects.filter(pk=self.task.pk).update(
            status=self.shipped, completed_at=self.FIRST_COMPLETION
        )

    def test_a_field_edit_leaves_a_concurrent_completion_alone(self):
        with self._while_the_request_runs(self._complete_elsewhere):
            response = self.client.patch(
                self.detail_url, {"title": "renamed"}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        stored = Task.objects.get(pk=self.task.pk)
        self.assertEqual(stored.title, "renamed")
        self.assertEqual(stored.status, self.shipped)
        self.assertEqual(stored.completed_at, self.FIRST_COMPLETION)

    def test_a_task_deleted_once_the_edit_landed_answers_like_a_missing_one(self):
        from workspace.projects.services.events import record_task_event

        def deleted_meanwhile(task, **kwargs):
            record_task_event(task, **kwargs)
            Task.objects.filter(pk=self.task.pk).delete()

        with mock.patch(
            "workspace.projects.services.tasks.record_task_event",
            side_effect=deleted_meanwhile,
        ):
            response = self.client.patch(
                self.detail_url, {"title": "renamed"}, format="json"
            )
        missing = self.client.patch(
            f"/api/v1/projects/tasks/{uuid.uuid4()}",
            {"title": "renamed"},
            format="json",
        )
        self.assertEqual(
            (response.status_code, response.content),
            (missing.status_code, missing.content),
        )

    def test_a_field_edit_answers_with_a_concurrent_completion(self):
        with self._while_the_request_runs(self._complete_elsewhere):
            response = self.client.patch(
                self.detail_url, {"title": "renamed"}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            (
                response.data["status"]["uuid"],
                response.data["status"]["category"],
                response.data["completed_at"],
            ),
            (str(self.shipped.pk), TaskStatus.Category.DONE, "2026-01-05T09:00:00Z"),
        )

    def test_asking_for_the_loaded_status_undoes_a_move_landed_meanwhile(self):
        with self._while_the_request_runs(self._complete_elsewhere):
            response = self.client.patch(
                self.detail_url, {"status": str(self.todo.uuid)}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        stored = Task.objects.get(pk=self.task.pk)
        self.assertEqual((stored.status, stored.completed_at), (self.todo, None))
        self.assertEqual(response.data["status"]["uuid"], str(self.todo.pk))

    def test_moving_into_done_keeps_a_stamp_landed_meanwhile(self):
        with self._while_the_request_runs(self._complete_elsewhere):
            response = self.client.patch(
                self.detail_url, {"status": str(self.done.uuid)}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        stored = Task.objects.get(pk=self.task.pk)
        self.assertEqual(stored.status, self.done)
        self.assertEqual(stored.completed_at, self.FIRST_COMPLETION)
        self.assertEqual(response.data["completed_at"], "2026-01-05T09:00:00Z")
        event = self.task.events.get(type=TaskEvent.Type.COMPLETED)
        self.assertEqual(event.from_status, "Shipped")

    def test_the_status_never_lands_without_its_stamp(self):
        with (
            mock.patch(
                "workspace.projects.services.tasks.record_task_event",
                side_effect=RuntimeError("worker died"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.patch(
                self.detail_url, {"status": str(self.done.uuid)}, format="json"
            )
        stored = Task.objects.get(pk=self.task.pk)
        self.assertEqual(
            (stored.status.category, stored.completed_at),
            (TaskStatus.Category.ACTIVE, None),
        )


class TaskUpdateEventTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(
            self.project, self.admin, title="Original", status=self.todo
        )
        self.task_url = f"/api/v1/projects/tasks/{self.task.uuid}"

    def _updated_events(self):
        return TaskEvent.objects.filter(task=self.task, type=TaskEvent.Type.UPDATED)

    def test_field_edit_records_updated_event(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(self.task_url, {"title": "Renamed"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        event = self._updated_events().get()
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.task_title, "Renamed")

    def test_start_date_change_records_one_updated_event(self):
        self.client.force_authenticate(self.member)
        for _ in range(2):
            response = self.client.patch(
                self.task_url, {"start_date": "2026-08-01"}, format="json"
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().get().actor, self.member)

    def test_status_only_change_records_move_not_update(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.task_url, {"status": str(self.done.uuid)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().count(), 0)
        self.assertTrue(
            TaskEvent.objects.filter(
                task=self.task, type=TaskEvent.Type.COMPLETED
            ).exists()
        )

    def test_noop_edit_records_nothing(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.task_url, {"title": "Original"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().count(), 0)

    def test_m2m_edit_records_updated_event(self):
        label = self.project.labels.create(name="bug", color="#ff0000")
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.task_url, {"labels": [str(label.uuid)]}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().count(), 1)

    def test_assignee_addition_records_assigned_not_updated(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.task_url, {"assignees": [str(self.admin.pk)]}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().count(), 0)
        self.assertTrue(
            TaskEvent.objects.filter(
                task=self.task, type=TaskEvent.Type.ASSIGNED
            ).exists()
        )

    def test_same_m2m_set_records_nothing(self):
        self.task.assignees.set([self.admin])
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            self.task_url, {"assignees": [str(self.admin.pk)]}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._updated_events().count(), 0)


class TaskEstimateApiTests(TaskApiMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.project.estimate_unit = "points"
        self.project.save(update_fields=["estimate_unit"])

    def test_create_with_estimate(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            self.tasks_url, {"title": "Sized", "estimate": "3.5"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["estimate"], "3.5")
        task = Task.objects.get(uuid=response.data["uuid"])
        self.assertEqual(task.estimate, Decimal("3.5"))

    def test_estimate_change_records_a_dedicated_event(self):
        task = create_task(
            self.project, self.admin, title="Sized", estimate=Decimal("3")
        )
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}", {"estimate": "5"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        event = task.events.get(type=TaskEvent.Type.ESTIMATED)
        self.assertEqual(event.from_value, "3")
        self.assertEqual(event.to_value, "5")
        # No generic UPDATED noise on top: the estimate has its own event.
        self.assertFalse(task.events.filter(type=TaskEvent.Type.UPDATED).exists())

    def test_equal_estimate_records_no_event(self):
        task = create_task(
            self.project, self.admin, title="Sized", estimate=Decimal("3.0")
        )
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}", {"estimate": "3"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(task.events.filter(type=TaskEvent.Type.ESTIMATED).exists())

    def test_clearing_the_estimate_snapshots_an_empty_to_value(self):
        task = create_task(
            self.project, self.admin, title="Sized", estimate=Decimal("2")
        )
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/v1/projects/tasks/{task.uuid}", {"estimate": None}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        task.refresh_from_db()
        self.assertIsNone(task.estimate)
        event = task.events.get(type=TaskEvent.Type.ESTIMATED)
        self.assertEqual(event.from_value, "2")
        self.assertEqual(event.to_value, "")

    def test_invalid_estimates_are_rejected(self):
        task = create_task(self.project, self.admin, title="Sized")
        self.client.force_authenticate(self.member)
        for bad in ("-1", "abc", "3.55", "123456"):
            response = self.client.patch(
                f"/api/v1/projects/tasks/{task.uuid}", {"estimate": bad}, format="json"
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, bad)

    def test_estimate_ordering_sorts_unestimated_last(self):
        create_task(self.project, self.admin, title="five", estimate=Decimal("5"))
        create_task(self.project, self.admin, title="one", estimate=Decimal("1"))
        create_task(self.project, self.admin, title="none")
        self.client.force_authenticate(self.member)
        response = self.client.get(self.tasks_url, {"ordering": "estimate"})
        self.assertEqual([t["title"] for t in response.data], ["one", "five", "none"])
        response = self.client.get(self.tasks_url, {"ordering": "-estimate"})
        self.assertEqual([t["title"] for t in response.data], ["five", "one", "none"])


class TaskShapeTests(TaskApiMixin, APITestCase):
    """What a task looks like on the wire."""

    def setUp(self):
        super().setUp()
        self.label = self.project.labels.create(name="bug", color="#ff0000")
        self.epic = self.project.epics.create(name="Launch")
        self.task = create_task(
            self.project,
            self.admin,
            title="Ship it",
            assignees=[self.member],
            labels=[self.label],
            epic=self.epic,
        )
        self.detail_url = f"/api/v1/projects/tasks/{self.task.uuid}"
        self.client.force_authenticate(self.member)

    def test_relations_read_as_small_objects(self):
        data = self.client.get(self.detail_url).data
        self.assertEqual(
            data["project"],
            {
                "uuid": str(self.project.uuid),
                "name": "Website",
                "key": self.project.key,
            },
        )
        self.assertEqual(data["status"]["name"], "Backlog")
        self.assertEqual(data["status"]["category"], "backlog")
        self.assertEqual(
            data["assignees"],
            [
                {
                    "id": self.member.pk,
                    "username": "member1",
                    "first_name": "",
                    "last_name": "",
                    "avatar_url": f"/api/v1/users/{self.member.pk}/avatar",
                }
            ],
        )
        self.assertEqual(
            data["labels"],
            [{"uuid": str(self.label.uuid), "name": "bug", "color": "#ff0000"}],
        )
        self.assertEqual(data["epic"]["name"], "Launch")
        self.assertIsNone(data["sprint"])
        self.assertEqual(data["created_by"]["username"], "admin1")

    def test_relations_are_written_by_identifier_under_the_same_name(self):
        response = self.client.patch(
            self.detail_url,
            {
                "status": str(self.todo.uuid),
                "assignees": [self.admin.pk],
                "labels": [],
                "epic": None,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["status"]["uuid"], str(self.todo.uuid))
        self.assertEqual(
            [user["id"] for user in response.data["assignees"]], [self.admin.pk]
        )
        self.assertEqual(response.data["labels"], [])
        self.assertIsNone(response.data["epic"])

    def test_a_relation_of_another_project_answers_like_an_unknown_one(self):
        other = create_project(self.admin, name="Other")
        theirs = other.statuses.first()

        def refusal(pk):
            response = self.client.patch(
                self.detail_url, {"status": str(pk)}, format="json"
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            return response.content.replace(str(pk).encode(), b"<pk>")

        self.assertEqual(refusal(theirs.uuid), refusal(uuid.uuid4()))

    def test_instants_are_utc_whatever_the_callers_zone(self):
        set_setting(self.member, "core", "timezone", "Asia/Tokyo")
        self.addCleanup(cache.clear)
        self.client.force_authenticate(None)
        self.client.force_login(self.member)
        data = self.client.get(self.detail_url).json()
        self.assertTrue(data["created_at"].endswith("Z"), data["created_at"])

    def test_the_list_costs_the_same_whatever_the_number_of_tasks(self):
        def queries():
            with self.assertNumQueries(FuzzyInt(1, 12)) as context:
                self.client.get(self.tasks_url)
            return len(context.captured_queries)

        queries()  # fills the per-user caches, which a cold request reads
        few = queries()
        for i in range(5):
            create_task(
                self.project,
                self.admin,
                title=f"more {i}",
                assignees=[self.member],
                labels=[self.label],
                epic=self.epic,
            )
        self.assertEqual(queries(), few)


class TaskOutOfReachTests(TaskApiMixin, APITestCase):
    """A task is addressed without its project: one of a project the caller
    cannot open must answer exactly like one that does not exist."""

    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Private")
        self.client.force_authenticate(self.outsider)

    def _answers(self, method, suffix="", body=None):
        send = getattr(self.client, method)
        hidden = send(
            f"/api/v1/projects/tasks/{self.task.uuid}{suffix}", body, format="json"
        )
        absent = send(
            f"/api/v1/projects/tasks/{uuid.uuid4()}{suffix}", body, format="json"
        )
        return hidden, absent

    def test_reading_writing_and_deleting(self):
        for method, body in (
            ("get", None),
            ("patch", {"title": "Mine now"}),
            ("delete", None),
        ):
            with self.subTest(method=method):
                hidden, absent = self._answers(method, body=body)
                self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Private")

    def test_watching(self):
        for method, body in (("put", {"state": "watching"}), ("delete", None)):
            with self.subTest(method=method):
                hidden, absent = self._answers(method, "/watch", body)
                self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(hidden.content, absent.content)

    def test_asking_what_can_be_done(self):
        absent = uuid.uuid4()
        url = "/api/v1/projects/available-actions"
        hidden = self.client.post(url, {"uuids": [str(self.task.uuid)]}, format="json")
        unknown = self.client.post(url, {"uuids": [str(absent)]}, format="json")
        self.assertEqual(hidden.data, {str(self.task.uuid): []})
        self.assertEqual(unknown.data, {str(absent): []})


class FuzzyInt(int):
    """An int equal to any value of a range, for an upper bound on queries."""

    def __new__(cls, lowest, highest):
        value = super().__new__(cls, highest)
        value.lowest, value.highest = lowest, highest
        return value

    def __eq__(self, other):
        return self.lowest <= other <= self.highest

    __hash__ = int.__hash__


class ColumnDeletedMeanwhileTests(TaskApiMixin, APITestCase):
    """A column deleted between the validation of a request and its write
    answers like one that was never there, and nothing is written."""

    def setUp(self):
        super().setUp()
        self.review = create_status(
            self.project, name="Review", category=TaskStatus.Category.ACTIVE
        )
        self.task = create_task(self.project, self.admin, title="A", status=self.todo)
        self.client.force_authenticate(self.member)

    def _refusals(self, service, send):
        """What *send* gets for a column deleted as *service* begins, then for
        one that does not exist."""
        target = f"workspace.projects.views.tasks.{service}"
        real = getattr(tasks_views, service)

        def deleted_first(*args, **kwargs):
            TaskStatus.objects.filter(pk=self.review.pk).delete()
            return real(*args, **kwargs)

        with mock.patch(target, side_effect=deleted_first) as called:
            gone = send(str(self.review.pk))
        called.assert_called_once()
        return gone, send(str(uuid.uuid4()))

    def _assert_refused_alike(self, service, send):
        gone, unknown = self._refusals(service, send)
        self.assertEqual(gone.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(gone.json(), unknown.json())
        self.assertEqual(self.project.tasks.count(), 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "A")
        self.assertEqual(self.task.status, self.todo)

    def test_create(self):
        self._assert_refused_alike(
            "create_task",
            lambda column: self.client.post(
                self.tasks_url, {"title": "B", "status": column}, format="json"
            ),
        )

    def test_update(self):
        self._assert_refused_alike(
            "update_task",
            lambda column: self.client.patch(
                f"/api/v1/projects/tasks/{self.task.uuid}",
                {"title": "B", "status": column},
                format="json",
            ),
        )

    def test_batch_move(self):
        self._assert_refused_alike(
            "move_tasks",
            lambda column: self.client.post(
                f"{self.tasks_url}/batch",
                {
                    "action": "move",
                    "uuids": [str(self.task.uuid)],
                    "data": {"status": column},
                },
                format="json",
            ),
        )

    def test_reorder(self):
        self._assert_refused_alike(
            "reorder_tasks",
            lambda column: self.client.post(
                f"{self.tasks_url}/reorder",
                {"status": column, "uuids": [str(self.task.uuid)]},
                format="json",
            ),
        )

    def test_complete_answers_409(self):
        """The request names no column: the state of the project refuses it."""
        with mock.patch(
            "workspace.projects.services.tasks.first_done_status",
            return_value=self.review,
        ):
            TaskStatus.objects.filter(pk=self.review.pk).delete()
            response = self.client.post(
                f"/api/v1/projects/tasks/{self.task.uuid}/complete"
            )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
