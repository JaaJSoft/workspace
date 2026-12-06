import re

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.tests.agents import tool_context
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.streams import OpenStream
from workspace.projects.ai_tools import MoveTaskParams, ProjectsToolProvider
from workspace.projects.services.revisions import next_revision, project_revision
from workspace.projects.services.tasks import create_task
from workspace.projects.sse_provider import SLUG
from workspace.projects.urls import urlpatterns
from workspace.projects.views.context import ProjectContextMixin

from .base import ProjectTestMixin


def announced(user):
    entries, _position = read_user_events(SLUG, user.pk)
    return [(event["type"], event["data"]) for _position, event in entries]


class _LiveUpdatesBase(ProjectTestMixin):
    def setUp(self):
        cache.clear()
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Ship it")
        self.api = f"/api/v1/projects/{self.project.uuid}"

    def tearDown(self):
        cache.clear()


class ProjectEventApiTests(_LiveUpdatesBase, APITestCase):
    def _patch_task(self, user, **data):
        self.client.force_authenticate(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(
                f"/api/v1/projects/tasks/{self.task.uuid}", data, format="json"
            )

    def test_a_task_change_reaches_every_member_the_author_included(self):
        """The author's other tabs follow too; their own tab skips the echo."""
        response = self._patch_task(self.member, title="Ship it today")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        for user in (self.admin, self.member):
            [(event_type, data)] = announced(user)
            self.assertEqual(event_type, "projects.task.updated")
            self.assertEqual(data["uuid"], str(self.task.uuid))
            self.assertEqual(data["project"], str(self.project.uuid))
        self.assertEqual(announced(self.outsider), [])

    def test_the_event_carries_no_content(self):
        """Pages re-render through their own access-checked views."""
        self._patch_task(self.member, title="Secret roadmap")
        [(_type, data)] = announced(self.admin)
        self.assertEqual(set(data), {"uuid", "project", "revision"})

    def test_users_reaching_the_project_through_a_group_are_told(self):
        team = Group.objects.create(name="Team")
        self.outsider.groups.add(team)
        self.project.groups.add(team)

        self._patch_task(self.admin, title="Ship it today")

        self.assertEqual(len(announced(self.outsider)), 1)

    def test_a_reorder_names_its_column_and_no_task(self):
        other = create_task(self.project, self.admin, title="Other")
        backlog = self.project.statuses.get(name="Backlog")
        self.client.force_authenticate(self.member)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"{self.api}/tasks/reorder",
                {
                    "status": str(backlog.uuid),
                    "uuids": [str(other.uuid), str(self.task.uuid)],
                },
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        [(event_type, data)] = announced(self.admin)
        self.assertEqual(event_type, "projects.task.reordered")
        self.assertEqual(set(data), {"project", "status", "revision"})
        self.assertEqual(data["status"], str(backlog.uuid))

    def test_a_refused_write_announces_nothing(self):
        self.client.force_authenticate(self.member)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f"{self.api}/tasks/reorder",
                {"status": "not-a-uuid", "uuids": []},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(announced(self.admin), [])

    def test_a_read_announces_nothing(self):
        self.client.force_authenticate(self.member)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.get(f"{self.api}/tasks")
        self.assertEqual(announced(self.admin), [])

    def test_a_personal_notification_level_announces_nothing(self):
        self.client.force_authenticate(self.member)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.put(
                f"{self.api}/notification-level", {"level": "none"}, format="json"
            )
        self.assertLess(response.status_code, 400)
        self.assertEqual(announced(self.admin), [])

    def test_a_member_stream_delivers_the_change_as_the_stream_sends_it(self):
        stream = OpenStream(self.member, SLUG)
        stream.open()
        self._patch_task(self.admin, title="Ship it today")

        stream.wake()

        [(_slug, message, _position)] = stream.sent
        self.assertEqual(message["type"], "projects.task.updated")
        self.assertEqual(message["subject"], str(self.task.uuid))
        self.assertEqual(message["actor"]["id"], self.admin.pk)


class EachWriteSaysWhatItWroteTests(_LiveUpdatesBase, APITestCase):
    """One type per thing a project holds and per thing that happens to it."""

    def _send(self, method, path, body=None, user=None):
        self.client.force_authenticate(user or self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = getattr(self.client, method)(path, body, format="json")
        self.assertLess(response.status_code, 300, response.data)
        return response

    def _told(self, user=None):
        """``[(type, data without its revision)]`` *user* was told."""
        return [
            (event_type, {key: data[key] for key in data if key != "revision"})
            for event_type, data in announced(user or self.member)
        ]

    def _in_the_project(self, **about):
        return {"project": str(self.project.uuid), **about}

    def test_a_task_from_its_creation_to_its_deletion(self):
        created = self._send("post", f"{self.api}/tasks", {"title": "New"}).data
        self._send("delete", f"/api/v1/projects/tasks/{created['uuid']}")

        about = self._in_the_project(uuid=created["uuid"])
        self.assertEqual(
            self._told(),
            [("projects.task.created", about), ("projects.task.deleted", about)],
        )

    def test_a_part_of_a_task_names_the_task(self):
        task = f"/api/v1/projects/tasks/{self.task.uuid}"
        comment = self._send("post", f"{task}/comments", {"body": "Looks good"}).data
        step = self._send("post", f"{task}/subtasks", {"title": "Write it"}).data
        self._send("delete", f"/api/v1/projects/subtasks/{step['uuid']}")

        def part(row):
            return self._in_the_project(uuid=row["uuid"], task=str(self.task.uuid))

        self.assertEqual(
            self._told(),
            [
                ("projects.comment.created", part(comment)),
                ("projects.subtask.created", part(step)),
                ("projects.subtask.deleted", part(step)),
            ],
        )

    def test_what_the_board_is_made_of(self):
        label = self._send(
            "post", f"{self.api}/labels", {"name": "Bug", "color": "#ff0000"}
        ).data
        self._send("patch", f"/api/v1/projects/labels/{label['uuid']}", {"name": "Fix"})
        self._send("delete", f"/api/v1/projects/labels/{label['uuid']}")
        columns = [str(pk) for pk in self.project.statuses.values_list("pk", flat=True)]
        self._send("post", f"{self.api}/statuses/reorder", {"uuids": columns[::-1]})

        about = self._in_the_project(uuid=label["uuid"])
        self.assertEqual(
            self._told(),
            [
                ("projects.label.created", about),
                ("projects.label.updated", about),
                ("projects.label.deleted", about),
                ("projects.status.reordered", self._in_the_project()),
            ],
        )

    def test_a_batch_says_it_of_each_task(self):
        other = create_task(self.project, self.admin, title="Other")
        uuids = [str(self.task.uuid), str(other.uuid)]
        batch = f"{self.api}/tasks/batch"
        self._send(
            "post",
            batch,
            {"action": "edit", "uuids": uuids, "data": {"priority": "high"}},
        )
        self._send("post", batch, {"action": "delete", "uuids": uuids})

        self.assertEqual(
            self._told(),
            [
                *(
                    ("projects.task.updated", self._in_the_project(uuid=u))
                    for u in uuids
                ),
                *(
                    ("projects.task.deleted", self._in_the_project(uuid=u))
                    for u in uuids
                ),
            ],
        )

    def test_a_row_is_named_as_stored_however_the_request_spelled_it(self):
        """A page matches the uuid of an event against the one it holds."""
        other = create_task(self.project, self.admin, title="Other")
        backlog = self.project.statuses.get(name="Backlog")
        shouted = [str(task.uuid).upper() for task in (self.task, other)]
        self._send(
            "post",
            f"{self.api}/tasks/reorder",
            {"status": str(backlog.uuid).upper(), "uuids": shouted},
        )
        self._send(
            "post", f"{self.api}/tasks/batch", {"action": "delete", "uuids": shouted}
        )

        self.assertEqual(
            self._told(),
            [
                (
                    "projects.task.reordered",
                    self._in_the_project(status=str(backlog.uuid)),
                ),
                *(
                    ("projects.task.deleted", self._in_the_project(uuid=str(task.uuid)))
                    for task in (self.task, other)
                ),
            ],
        )

    def test_a_member_taken_out_is_told_so(self):
        added = self._send(
            "post", f"{self.api}/members", {"user": self.outsider.pk, "role": "member"}
        ).data
        self._send("delete", f"/api/v1/projects/members/{added['uuid']}")

        about = self._in_the_project(uuid=added["uuid"])
        self.assertEqual(
            self._told(self.outsider),
            [("projects.member.added", about), ("projects.member.removed", about)],
        )

    def test_a_project_from_its_creation_to_its_deletion(self):
        created = self._send("post", "/api/v1/projects", {"name": "Launch"}).data
        project = f"/api/v1/projects/{created['uuid']}"
        self._send("patch", project, {"name": "Launch day"})
        self._send("delete", project)

        about = {"uuid": created["uuid"]}
        self.assertEqual(
            self._told(self.admin),
            [
                ("projects.project.created", about),
                ("projects.project.updated", about),
                ("projects.project.deleted", about),
            ],
        )
        self.assertEqual(self._told(self.member), [])

    def test_a_deleted_project_is_told_to_those_who_could_open_it(self):
        """Read before the rows that said so went with the project."""
        self._send("delete", self.api)

        about = {"uuid": str(self.project.uuid)}
        self.assertEqual(self._told(), [("projects.project.deleted", about)])
        (deleted,) = read_user_events(SLUG, self.member.pk)[0]
        self.assertEqual(deleted[1]["subject"], str(self.project.uuid))


class EveryWriteDeclaresItsEventTests(TestCase):
    def test_a_write_of_a_project_view_names_what_it_announces(self):
        """A view that forgot would change the project and tell nobody: it
        names an event for each write it takes, or None for one that changes
        nothing anyone else is shown."""
        silent = sorted(
            f"{view.__name__}.{method}"
            for view in {pattern.callback.view_class for pattern in urlpatterns}
            if issubclass(view, ProjectContextMixin)
            for method in ("post", "put", "patch", "delete")
            if method in view.http_method_names
            and hasattr(view, method)
            and method.upper() not in view.announces
        )
        self.assertEqual(silent, [])


class AssistantChangeTests(_LiveUpdatesBase, TestCase):
    def test_a_task_moved_by_the_assistant_is_announced(self):
        with self.captureOnCommitCallbacks(execute=True):
            ProjectsToolProvider().move_task(
                tool_context(user=self.member),
                MoveTaskParams(task_uuid=str(self.task.uuid), status="Done"),
            )
        [(event_type, data)] = announced(self.admin)
        self.assertEqual(event_type, "projects.task.updated")
        self.assertEqual(data["uuid"], str(self.task.uuid))


class PageRevisionTests(_LiveUpdatesBase, TestCase):
    def _rendered_revision(self, path):
        self.client.force_login(self.member)
        response = self.client.get(path, headers={"X-Alpine-Request": "true"})
        self.assertEqual(response.status_code, 200)
        match = re.search(r'data-project-revision="(\d+)"', response.content.decode())
        return int(match.group(1))

    def _change(self):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(
                f"/api/v1/projects/tasks/{self.task.uuid}",
                {"title": "Ship it today"},
                content_type="application/json",
            )
        [(_type, data)] = announced(self.member)
        return data["revision"]

    def test_a_page_rendered_before_a_change_is_behind_it(self):
        shown = self._rendered_revision(f"/projects/{self.project.uuid}/board")
        self.assertGreater(self._change(), shown)

    def test_a_page_rendered_after_a_change_covers_it(self):
        """The author's own refresh lands here, so their tab skips the echo."""
        revision = self._change()
        shown = self._rendered_revision(f"/projects/{self.project.uuid}/board")
        self.assertGreaterEqual(shown, revision)

    def test_the_task_panel_carries_its_revision(self):
        revision = self._change()
        shown = self._rendered_revision(
            f"/projects/{self.project.uuid}/tasks/{self.task.uuid}/panel"
        )
        self.assertGreaterEqual(shown, revision)

    def test_a_lost_counter_restarts_above_every_revision_shown(self):
        """An evicted key must not leave pages believing they are up to date."""
        shown = next_revision(self.project.uuid)
        cache.clear()
        self.assertGreater(project_revision(self.project.uuid), shown)
        self.assertGreater(next_revision(self.project.uuid), shown)
