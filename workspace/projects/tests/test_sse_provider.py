import re
import uuid
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from workspace import projects
from workspace.ai.tests.agents import tool_context
from workspace.core.sse_registry import read_user_events
from workspace.core.tests.streams import OpenStream
from workspace.projects.ai_tools import (
    CommentOnTaskParams,
    MoveTaskParams,
    ProjectsToolProvider,
)
from workspace.projects.models import ProjectMember, Task
from workspace.projects.services import revisions
from workspace.projects.services.bulk import delete_tasks
from workspace.projects.services.links import create_link, delete_link
from workspace.projects.services.members import add_member, change_member_role
from workspace.projects.services.projects import create_project, delete_project
from workspace.projects.services.revisions import next_revision, project_revision
from workspace.projects.services.tasks import (
    create_task,
    delete_task,
    reorder_tasks,
    update_task,
)
from workspace.projects.sse_provider import SLUG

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
        shouted = [str(task.uuid).upper() for task in (other, self.task)]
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
                # In the order the service locked them, whatever the request's.
                *(
                    ("projects.task.deleted", self._in_the_project(uuid=uuid))
                    for uuid in sorted(str(task.uuid) for task in (other, self.task))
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


class OnlyServicesAnnounceTests(SimpleTestCase):
    def test_nothing_outside_the_services_announces(self):
        """One fact has one emitter, the service that writes it. A view or a
        tool announcing next to the service it calls says it twice, and one
        announcing in its place leaves every other caller silent."""
        module = Path(projects.__file__).parent
        announcing = re.compile(
            r"\b(?:emit|announce|announce_each|push_event|notify_sse)\("
        )
        elsewhere = sorted(
            path.relative_to(module).as_posix()
            for path in module.rglob("*.py")
            if not {"services", "tests", "migrations"} & set(path.parts)
            and announcing.search(path.read_text(encoding="utf-8"))
        )
        self.assertEqual(elsewhere, [])


class WhoeverCallsTheServiceTests(_LiveUpdatesBase, TestCase):
    """A request is one caller of a service among others: what the service
    announces, it announces for all of them."""

    def _types(self, user=None):
        return [event_type for event_type, _data in announced(user or self.admin)]

    def test_a_task_moved_by_the_assistant_is_announced(self):
        with self.captureOnCommitCallbacks(execute=True):
            ProjectsToolProvider().move_task(
                tool_context(user=self.member),
                MoveTaskParams(task_uuid=str(self.task.uuid), status="Done"),
            )
        [(event_type, data)] = announced(self.admin)
        self.assertEqual(event_type, "projects.task.updated")
        self.assertEqual(data["uuid"], str(self.task.uuid))

    def test_a_comment_posted_by_the_assistant_is_announced_once(self):
        with self.captureOnCommitCallbacks(execute=True):
            ProjectsToolProvider().comment_on_task(
                tool_context(user=self.member),
                CommentOnTaskParams(task_uuid=str(self.task.uuid), body="On it."),
            )
        [(event_type, data)] = announced(self.admin)
        self.assertEqual(event_type, "projects.comment.created")
        self.assertEqual(data["task"], str(self.task.uuid))

    def test_a_service_called_with_no_request_announces(self):
        with self.captureOnCommitCallbacks(execute=True):
            task = create_task(self.project, self.admin, title="From a script")
            add_member(self.project, self.outsider)
            delete_task(task, actor=self.admin)

        self.assertEqual(
            self._types(),
            ["projects.task.created", "projects.member.added", "projects.task.deleted"],
        )

    def test_a_task_changed_in_two_ways_at_once_is_said_once(self):
        """A request that edits a task and moves it goes through one service,
        which says it once, not once per thing it changed."""
        done = self.project.statuses.get(name="Done")
        with self.captureOnCommitCallbacks(execute=True):
            update_task(
                self.task, {"title": "Ship it today", "status": done}, actor=self.admin
            )

        self.assertEqual(self._types(), ["projects.task.updated"])

    def test_a_drop_into_another_column_names_the_task_that_moved(self):
        other = create_task(self.project, self.admin, title="Other")
        done = self.project.statuses.get(name="Done")
        with self.captureOnCommitCallbacks(execute=True):
            reorder_tasks(self.project, done, [other.uuid], actor=self.admin)

        self.assertEqual(
            announced(self.member),
            [
                ("projects.task.reordered", self._about(status=str(done.uuid))),
                ("projects.task.updated", self._about(uuid=str(other.uuid))),
            ],
        )

    def _about(self, **about):
        return {"project": str(self.project.uuid), "revision": mock.ANY, **about}

    def test_a_batch_whose_readers_cannot_be_read_still_lands(self):
        """Who is told is read with the rest of the announcement, once the
        write has committed: failing to read it takes nothing back."""
        with (
            mock.patch(
                "workspace.projects.services.announcements.project_readers",
                side_effect=RuntimeError("no answer"),
            ),
            self.assertLogs("django.test", "ERROR"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            deleted = delete_tasks(self.project, [self.task.uuid], actor=self.admin)

        self.assertEqual(deleted, 1)
        self.assertFalse(Task.objects.filter(pk=self.task.pk).exists())
        self.assertEqual(announced(self.admin), [])

    def test_a_role_changed_since_the_row_was_read_is_announced(self):
        """Whether a role changed is the stored row's to say, not the copy a
        request loaded before another one promoted the member."""
        read_before = ProjectMember.objects.get(pk=self.membership.pk)
        change_member_role(self.membership, ProjectMember.Role.ADMIN)

        with self.captureOnCommitCallbacks(execute=True):
            change_member_role(read_before, ProjectMember.Role.MEMBER, actor=self.admin)

        self.assertEqual(self._types(), ["projects.member.updated"])
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.role, ProjectMember.Role.MEMBER)

    def test_a_role_the_member_already_has_is_no_news(self):
        read_before = ProjectMember.objects.get(pk=self.membership.pk)
        change_member_role(self.membership, ProjectMember.Role.ADMIN)

        with self.captureOnCommitCallbacks(execute=True):
            change_member_role(read_before, ProjectMember.Role.ADMIN, actor=self.admin)

        self.assertEqual(self._types(), [])


class LinkBetweenTwoProjectsTests(_LiveUpdatesBase, TestCase):
    """A link between two projects shows to whoever reaches both. They are
    told of it once per project, by that project's own task. Someone who
    reaches one of the two is told nothing: the link must not leak."""

    def setUp(self):
        super().setUp()
        self.elsewhere = create_project(self.outsider, name="Elsewhere")
        self.far = create_task(self.elsewhere, self.outsider, title="Far")
        # The admin reaches both; the member only here, the outsider only there.
        add_member(self.elsewhere, self.admin)

    def _here(self, link):
        return {
            "project": str(self.project.uuid),
            "task": str(self.task.uuid),
            "uuid": str(link.uuid),
            "revision": mock.ANY,
        }

    def _there(self, link):
        return {
            "project": str(self.elsewhere.uuid),
            "task": str(self.far.uuid),
            "uuid": str(link.uuid),
            "revision": mock.ANY,
        }

    def test_who_reaches_both_is_told_of_the_link_by_each_project_s_task(self):
        with self.captureOnCommitCallbacks(execute=True):
            link = create_link(self.task, self.far, "blocks", actor=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            delete_link(link, actor=self.admin)

        self.assertEqual(
            announced(self.admin),
            [
                ("projects.link.created", self._here(link)),
                ("projects.link.created", self._there(link)),
                ("projects.link.deleted", self._here(link)),
                ("projects.link.deleted", self._there(link)),
            ],
        )

    def test_who_reaches_one_project_is_told_nothing_of_the_link(self):
        with self.captureOnCommitCallbacks(execute=True):
            link = create_link(self.task, self.far, "blocks", actor=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            delete_link(link, actor=self.admin)

        self.assertEqual(announced(self.member), [])
        self.assertEqual(announced(self.outsider), [])

    def test_a_link_inside_one_project_is_told_once(self):
        other = create_task(self.project, self.admin, title="Other")
        with self.captureOnCommitCallbacks(execute=True):
            link = create_link(other, self.task, "blocked_by", actor=self.admin)

        # It starts from the task that blocks, whichever end asked for it.
        self.assertEqual(
            announced(self.member), [("projects.link.created", self._here(link))]
        )

    def test_a_deleted_task_takes_its_link_out_of_the_other_project(self):
        link = create_link(self.task, self.far, "blocks", actor=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            delete_task(self.far, actor=self.outsider)

        self.assertEqual(
            announced(self.admin),
            [
                ("projects.link.deleted", self._here(link)),
                ("projects.task.deleted", mock.ANY),
            ],
        )
        self.assertEqual(announced(self.member), [])
        self.assertEqual(
            [event_type for event_type, _data in announced(self.outsider)],
            ["projects.task.deleted"],
        )

    def test_so_does_a_batch_of_deleted_tasks(self):
        link = create_link(self.far, self.task, "relates_to", actor=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            delete_tasks(self.elsewhere, [self.far.uuid], actor=self.outsider)

        self.assertEqual(
            announced(self.admin)[0], ("projects.link.deleted", self._here(link))
        )
        self.assertEqual(announced(self.member), [])

    def test_so_does_a_deleted_project(self):
        link = create_link(self.task, self.far, "blocks", actor=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            delete_project(self.elsewhere, actor=self.outsider)

        self.assertEqual(
            announced(self.admin)[0], ("projects.link.deleted", self._here(link))
        )
        self.assertEqual(announced(self.member), [])
        self.assertEqual(
            [event_type for event_type, _data in announced(self.outsider)],
            ["projects.project.deleted"],
        )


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

    def test_pages_rendered_without_a_change_show_one_revision(self):
        """The first page of a project with no counter starts one, read after
        its own revision, so the pages after it agree."""
        path = f"/projects/{self.project.uuid}/board"
        self._rendered_revision(path)
        self.assertEqual(self._rendered_revision(path), self._rendered_revision(path))

    def test_a_board_read_again_without_a_change_revalidates(self):
        """Its ETag hashes the page, revision included."""
        self.client.force_login(self.member)
        path = f"/projects/{self.project.uuid}/board"
        self.client.get(path, headers={"X-Alpine-Request": "true"})
        etag = self.client.get(path, headers={"X-Alpine-Request": "true"})["ETag"]

        response = self.client.get(
            path, headers={"X-Alpine-Request": "true", "If-None-Match": etag}
        )

        self.assertEqual(response.status_code, 304)

    def test_a_project_out_of_reach_leaves_no_counter(self):
        """A uuid the caller does not reach must not leave a key in the
        cache for good."""
        elsewhere = create_project(self.outsider, name="Elsewhere")
        self.client.force_login(self.member)
        for project_uuid in (elsewhere.uuid, uuid.uuid4()):
            with self.subTest(project=project_uuid):
                response = self.client.get(f"/projects/{project_uuid}/board")

                self.assertEqual(response.status_code, 404)
                self.assertIsNone(
                    cache.get(revisions._REVISION_KEY.format(project_uuid=project_uuid))
                )

    def test_a_lost_counter_restarts_above_every_revision_shown(self):
        """An evicted key must not leave pages believing they are up to date."""
        shown = next_revision(self.project.uuid)
        cache.clear()
        self.assertGreater(project_revision(self.project.uuid), shown)
        self.assertGreater(next_revision(self.project.uuid), shown)

    def test_a_page_settling_late_never_puts_back_an_older_counter(self):
        """A page reads its revision, a change lands and another page shows
        it, the counter is lost, then the first page settles: the next change
        must still be newer than what the second page shows."""
        for counted in (True, False):
            with self.subTest(counter_before_the_read=counted):
                cache.clear()
                if counted:
                    next_revision(self.project.uuid)
                read = project_revision(self.project.uuid)
                shown_elsewhere = next_revision(self.project.uuid)
                cache.clear()

                revisions.settle_revision(self.project.uuid, read)

                self.assertGreater(next_revision(self.project.uuid), shown_elsewhere)
