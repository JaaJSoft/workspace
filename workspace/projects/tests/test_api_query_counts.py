"""Query counts of the project endpoints that act on many rows at once.

Each test builds the same scene with a few rows and with twice as many, and
asserts the request costs the same number of queries on both. The first
scene only warms the per-user caches.
"""

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from workspace.files.services import tree
from workspace.projects.models import Project, Sprint, TaskWatcher
from workspace.projects.services.file_links import link_files
from workspace.projects.services.members import add_member
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task

from .base import ProjectTestMixin

SMALL = 2
LARGE = 2 * SMALL


class QueryCountTestsBase(ProjectTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def tearDown(self):
        cache.clear()

    def _project(self, project_type=Project.Type.KANBAN):
        project = create_project(
            self.admin,
            name=f"Scene {Project.objects.count()}",
            project_type=project_type,
        )
        add_member(project, self.member)
        return project

    def _tasks(self, project, count, **kwargs):
        """*count* tasks, each watched by the member so a move notifies."""
        tasks = [
            create_task(project, self.admin, title=f"t{i}", **kwargs)
            for i in range(count)
        ]
        TaskWatcher.objects.bulk_create(
            TaskWatcher(task=task, user=self.member) for task in tasks
        )
        return tasks

    def _uuids(self, rows):
        return [str(row.uuid) for row in rows]

    def _queries(self, request):
        """The queries *request* runs, but those on notification rows: each
        moved task is notified on its own stream, one merge per task."""
        with CaptureQueriesContext(connection) as ctx:
            response = request()
        self.assertLess(response.status_code, 300, response.content)
        return [
            query["sql"]
            for query in ctx.captured_queries
            if '"notifications_notification"' not in query["sql"]
        ]

    def assertConstantQueries(self, scene):
        """*scene(n)* builds n rows and returns the request acting on them."""
        self._queries(scene(SMALL))
        small = self._queries(scene(SMALL))
        large = self._queries(scene(LARGE))
        self.assertEqual(
            len(small),
            len(large),
            f"{len(small)} queries for {SMALL} rows, {len(large)} for {LARGE}",
        )


class TaskBatchQueryCountTests(QueryCountTestsBase):
    def _batch(self, project, action, tasks, data):
        return lambda: self.client.post(
            f"/api/v1/projects/{project.uuid}/tasks/batch",
            {"action": action, "uuids": self._uuids(tasks), "data": data},
            format="json",
        )

    def test_move_to_a_done_column(self):
        def scene(n):
            project = self._project()
            done = project.statuses.get(name="Done")
            tasks = self._tasks(project, n)
            return self._batch(project, "move", tasks, {"status": str(done.uuid)})

        self.assertConstantQueries(scene)

    def test_move_onto_the_board_of_a_running_sprint(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            project.sprints.create(name="S1", state=Sprint.State.ACTIVE)
            todo = project.statuses.get(name="To do")
            tasks = self._tasks(project, n)
            return self._batch(project, "move", tasks, {"status": str(todo.uuid)})

        self.assertConstantQueries(scene)

    def test_set_the_running_sprint(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            sprint = project.sprints.create(name="S1", state=Sprint.State.ACTIVE)
            tasks = self._tasks(project, n)
            return self._batch(
                project, "set_sprint", tasks, {"sprint": str(sprint.uuid)}
            )

        self.assertConstantQueries(scene)


class TaskReorderQueryCountTests(QueryCountTestsBase):
    def test_reorder_across_columns(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            project.sprints.create(name="S1", state=Sprint.State.ACTIVE)
            todo = project.statuses.get(name="To do")
            tasks = self._tasks(project, n)
            return lambda: self.client.post(
                f"/api/v1/projects/{project.uuid}/tasks/reorder",
                {"status": str(todo.uuid), "uuids": self._uuids(tasks)},
                format="json",
            )

        self.assertConstantQueries(scene)


class SprintQueryCountTests(QueryCountTestsBase):
    def test_start(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            sprint = project.sprints.create(name="S1")
            self._tasks(project, n, sprint=sprint)
            return lambda: self.client.post(
                f"/api/v1/projects/sprints/{sprint.uuid}/start"
            )

        self.assertConstantQueries(scene)

    def test_complete_back_to_the_backlog(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            sprint = project.sprints.create(name="S1", state=Sprint.State.ACTIVE)
            todo = project.statuses.get(name="To do")
            self._tasks(project, n, status=todo, sprint=sprint)
            return lambda: self.client.post(
                f"/api/v1/projects/sprints/{sprint.uuid}/complete", {}, format="json"
            )

        self.assertConstantQueries(scene)

    def test_complete_into_the_next_sprint(self):
        def scene(n):
            project = self._project(Project.Type.SCRUM)
            sprint = project.sprints.create(name="S1", state=Sprint.State.ACTIVE)
            following = project.sprints.create(name="S2")
            todo = project.statuses.get(name="To do")
            self._tasks(project, n, status=todo, sprint=sprint)
            return lambda: self.client.post(
                f"/api/v1/projects/sprints/{sprint.uuid}/complete",
                {"move_to": str(following.uuid)},
                format="json",
            )

        self.assertConstantQueries(scene)


class ProjectConvertQueryCountTests(QueryCountTestsBase):
    def test_convert_to_scrum(self):
        def scene(n):
            project = self._project()
            todo = project.statuses.get(name="To do")
            self._tasks(project, n, status=todo)
            return lambda: self.client.post(
                f"/api/v1/projects/{project.uuid}/convert",
                {"type": "scrum"},
                format="json",
            )

        self.assertConstantQueries(scene)


class StatusDeleteQueryCountTests(QueryCountTestsBase):
    def test_delete_moving_the_tasks(self):
        def scene(n):
            project = self._project()
            todo = project.statuses.get(name="To do")
            in_progress = project.statuses.get(name="In progress")
            self._tasks(project, n, status=todo)
            return lambda: self.client.delete(
                f"/api/v1/projects/statuses/{todo.uuid}?move_to={in_progress.uuid}"
            )

        self.assertConstantQueries(scene)


class TaskDeleteQueryCountTests(QueryCountTestsBase):
    def test_delete_reads_no_project_per_linked_file(self):
        """Each link is unlinked on its own; none reads the project again."""

        def project_reads(links):
            task = create_task(self.project, self.admin, title=f"{links} links")
            files = [
                tree.create_file(
                    self.admin,
                    f"spec-{links}-{i}.md",
                    content=SimpleUploadedFile("spec.md", b"hi"),
                )
                for i in range(links)
            ]
            link_files(self.admin, task, files)
            queries = self._queries(
                lambda: self.client.delete(f"/api/v1/projects/tasks/{task.uuid}")
            )
            return [
                sql
                for sql in queries
                if sql.startswith("SELECT") and 'FROM "projects_project"' in sql
            ]

        self.assertEqual(len(project_reads(SMALL)), len(project_reads(LARGE)))


class AvailableActionsQueryCountTests(QueryCountTestsBase):
    def test_roles_are_read_once_for_every_project(self):
        group = Group.objects.create(name="Crew")
        self.member.groups.add(group)

        def scene(n):
            rows = []
            for i in range(n):
                project = create_project(self.admin, name=f"P{n}-{i}")
                if i % 2:
                    project.groups.add(group)
                else:
                    add_member(project, self.member)
                rows += [project, create_task(project, self.admin, title="t")]
            return lambda: self.client.post(
                "/api/v1/projects/available-actions",
                {"uuids": self._uuids(rows)},
                format="json",
            )

        self.client.force_authenticate(self.member)
        self.assertConstantQueries(scene)
