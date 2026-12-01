"""Bulk edit and bulk delete endpoints behind the selection toolbars."""

import datetime
import uuid as uuid_module
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import FileShare
from workspace.files.services import tree
from workspace.notifications.models import Notification
from workspace.projects.models import TaskEvent, TaskFileLink, TaskWatcher
from workspace.projects.services.bulk import bulk_update_tasks, delete_tasks
from workspace.projects.services.file_links import link_files
from workspace.projects.services.members import add_member
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task, move_tasks, reorder_tasks
from workspace.users.services.settings import set_setting

from .base import ProjectTestMixin

User = get_user_model()


class BulkTestsBase(ProjectTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.t1 = create_task(self.project, self.admin, title="t1")
        self.t2 = create_task(self.project, self.admin, title="t2")
        self.t3 = create_task(self.project, self.admin, title="t3")
        self.bug = self.project.labels.create(name="Bug", color="#ff0000")
        self.url = f"/api/v1/projects/{self.project.uuid}/tasks/batch"

    def tearDown(self):
        cache.clear()

    def _body(self, payload, action="edit"):
        """A selection and its changes, as the batch endpoint takes them."""
        payload = dict(payload)
        body = {"action": action, "uuids": payload.pop("tasks")}
        if action == "edit":
            body["data"] = payload
        return body

    def _post(self, payload, user=None, action="edit"):
        self.client.force_authenticate(user or self.member)
        return self.client.post(self.url, self._body(payload, action), format="json")

    def _delete(self, payload, user=None):
        return self._post(payload, user=user, action="delete")

    def _uuids(self, *tasks):
        return [str(t.uuid) for t in tasks]

    def _events(self, task, type):
        return TaskEvent.objects.filter(task=task, type=type)


class BulkEditTests(BulkTestsBase):
    def test_assign_adds_the_user_and_records_one_assigned_event_per_task(self):
        self.t1.assignees.add(self.admin)

        response = self._post(
            {"tasks": self._uuids(self.t1, self.t2), "assign": [self.member.pk]}
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([task["title"] for task in response.data], ["t1", "t2"])
        self.assertEqual(
            [[user["id"] for user in task["assignees"]] for task in response.data],
            [sorted([self.admin.pk, self.member.pk]), [self.member.pk]],
        )
        # Add semantics: the existing assignee stays.
        self.assertEqual(
            set(self.t1.assignees.values_list("pk", flat=True)),
            {self.admin.pk, self.member.pk},
        )
        self.assertEqual(list(self.t2.assignees.all()), [self.member])
        self.assertFalse(self.t3.assignees.exists())
        for task in (self.t1, self.t2):
            self.assertEqual(self._events(task, TaskEvent.Type.ASSIGNED).count(), 1)
            self.assertFalse(self._events(task, TaskEvent.Type.UPDATED).exists())
        self.assertFalse(self._events(self.t3, TaskEvent.Type.ASSIGNED).exists())

    def test_assigning_an_existing_assignee_is_a_no_op(self):
        self.t1.assignees.add(self.member)

        self._post({"tasks": self._uuids(self.t1), "assign": [self.member.pk]})

        self.assertFalse(self._events(self.t1, TaskEvent.Type.ASSIGNED).exists())

    def test_bulk_assign_collapses_to_one_notification_per_user(self):
        response = self._post(
            {
                "tasks": self._uuids(self.t1, self.t2, self.t3),
                "assign": [self.admin.pk],
            }
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        notifs = Notification.objects.filter(recipient=self.admin)
        self.assertEqual(notifs.count(), 1)
        notif = notifs.get()
        self.assertEqual(notif.actor, self.member)
        self.assertIn("3 tasks", notif.title)
        self.assertIn(self.project.name, notif.title)
        self.assertEqual(
            notif.url, f"/projects/{self.project.uuid}/tasks?assignee={self.admin.pk}"
        )
        # The actor is never notified of their own assignment.
        self.assertFalse(Notification.objects.filter(recipient=self.member).exists())

    def test_single_task_assignment_keeps_the_task_notification(self):
        self._post({"tasks": self._uuids(self.t1), "assign": [self.admin.pk]})

        notif = Notification.objects.get(recipient=self.admin)
        self.assertEqual(notif.task, self.t1)
        self.assertEqual(notif.stream, "assignment")

    def test_unassign_removes_the_user_and_records_an_update(self):
        self.t1.assignees.add(self.member, self.admin)
        self.t2.assignees.add(self.admin)

        self._post(
            {"tasks": self._uuids(self.t1, self.t2), "unassign": [self.member.pk]}
        )

        self.assertEqual(list(self.t1.assignees.all()), [self.admin])
        self.assertEqual(list(self.t2.assignees.all()), [self.admin])
        self.assertTrue(self._events(self.t1, TaskEvent.Type.UPDATED).exists())
        self.assertFalse(self._events(self.t2, TaskEvent.Type.UPDATED).exists())

    def test_labels_are_added_and_removed_as_sets(self):
        feature = self.project.labels.create(name="Feature", color="#00ff00")
        self.t1.labels.add(self.bug)
        self.t2.labels.add(feature)

        self._post(
            {
                "tasks": self._uuids(self.t1, self.t2),
                "add_labels": [str(feature.uuid)],
                "remove_labels": [str(self.bug.uuid)],
            }
        )

        self.assertEqual(list(self.t1.labels.all()), [feature])
        self.assertEqual(list(self.t2.labels.all()), [feature])
        self.assertTrue(self._events(self.t1, TaskEvent.Type.UPDATED).exists())
        self.assertFalse(self._events(self.t2, TaskEvent.Type.UPDATED).exists())

    def test_priority_and_due_date_are_set_where_they_differ(self):
        self.t1.priority = "high"
        self.t1.save(update_fields=["priority"])
        before = self.t1.updated_at

        self._post(
            {
                "tasks": self._uuids(self.t1, self.t2),
                "priority": "high",
                "due_date": "2030-01-15",
            }
        )

        for task in (self.t1, self.t2):
            task.refresh_from_db()
            self.assertEqual(task.priority, "high")
            self.assertEqual(task.due_date, datetime.date(2030, 1, 15))
            self.assertEqual(self._events(task, TaskEvent.Type.UPDATED).count(), 1)
        self.assertGreater(self.t1.updated_at, before)

    def test_null_due_date_clears_it(self):
        self.t1.due_date = datetime.date(2030, 1, 1)
        self.t1.save(update_fields=["due_date"])

        self._post({"tasks": self._uuids(self.t1, self.t2), "due_date": None})

        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.due_date)

    def test_a_due_date_before_one_planned_start_refuses_the_whole_lot(self):
        self.t1.start_date = datetime.date(2030, 6, 1)
        self.t1.save(update_fields=["start_date"])

        response = self._post(
            {
                "tasks": self._uuids(self.t1, self.t2),
                "due_date": "2030-01-15",
                "priority": "urgent",
            }
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        # Under the field that is refused: the tasks exist.
        self.assertEqual(list(response.data), ["data"])
        (refusal,) = response.data["data"]["due_date"]
        self.assertIn(str(self.t1.uuid), refusal)
        for task in (self.t1, self.t2):
            task.refresh_from_db()
            self.assertIsNone(task.due_date)
            self.assertEqual(task.priority, "medium")
            self.assertFalse(self._events(task, TaskEvent.Type.UPDATED).exists())

    def test_a_lot_refused_after_its_first_writes_leaves_nothing_behind(self):
        """A start date moved past the due date once the view checked it: the
        service writes and notifies for t1, then the lot is refused on t2.
        Nothing of t1's write survives, no notification, nothing queued."""

        def start_later_then_edit(project, uuids, **kwargs):
            self.t2.start_date = datetime.date(2030, 6, 1)
            self.t2.save(update_fields=["start_date"])
            return bulk_update_tasks(project, uuids, **kwargs)

        with (
            mock.patch(
                "workspace.projects.views.tasks.bulk_update_tasks",
                start_later_then_edit,
            ),
            self.captureOnCommitCallbacks() as callbacks,
        ):
            response = self._post(
                {
                    "tasks": self._uuids(self.t1, self.t2),
                    "assign": [self.admin.pk],
                    "due_date": "2030-01-15",
                }
            )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("due_date", response.data["data"])
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.due_date)
        self.assertFalse(self.t1.assignees.exists())
        self.assertFalse(self._events(self.t1, TaskEvent.Type.ASSIGNED).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.admin).exists())
        self.assertEqual(callbacks, [])

    def test_a_task_of_another_project_refuses_the_whole_lot(self):
        other = create_project(self.admin, name="Other")
        foreign = create_task(other, self.admin, title="foreign")

        response = self._post(
            {"tasks": self._uuids(self.t1, foreign), "priority": "low"}
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(str(foreign.uuid), response.data["uuids"][0])
        for task in (self.t1, foreign):
            task.refresh_from_db()
            self.assertEqual(task.priority, "medium")

    def test_a_task_out_of_reach_answers_like_one_that_does_not_exist(self):
        other = create_project(self.admin, name="Other")
        foreign = create_task(other, self.admin, title="foreign")
        absent = uuid_module.uuid4()

        hidden = self._post({"tasks": [str(foreign.uuid)], "priority": "low"})
        unknown = self._post({"tasks": [str(absent)], "priority": "low"})

        self.assertEqual(hidden.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            hidden.content.replace(str(foreign.uuid).encode(), b"<uuid>"),
            unknown.content.replace(str(absent).encode(), b"<uuid>"),
        )

    def test_no_operation_is_400(self):
        response = self._post({"tasks": self._uuids(self.t1)})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_conflicting_operations_are_400(self):
        response = self._post(
            {
                "tasks": self._uuids(self.t1),
                "assign": [self.member.pk],
                "unassign": [self.member.pk],
            }
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        response = self._post(
            {
                "tasks": self._uuids(self.t1),
                "add_labels": [str(self.bug.uuid)],
                "remove_labels": [str(self.bug.uuid)],
            }
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_repeated_ids_are_400(self):
        response = self._post(
            {"tasks": self._uuids(self.t1), "assign": [self.member.pk, self.member.pk]}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(self.t1.assignees.exists())
        response = self._post(
            {
                "tasks": self._uuids(self.t1),
                "add_labels": [str(self.bug.uuid), str(self.bug.uuid)],
            }
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(self.t1.labels.exists())

    def test_non_member_assignee_is_400(self):
        response = self._post(
            {"tasks": self._uuids(self.t1), "assign": [self.outsider.pk]}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(self.t1.assignees.exists())

    def test_label_of_another_project_is_400(self):
        other = create_project(self.admin, name="Other")
        foreign_label = other.labels.create(name="Nope", color="#000000")
        response = self._post(
            {"tasks": self._uuids(self.t1), "add_labels": [str(foreign_label.uuid)]}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_priority_is_400(self):
        response = self._post({"tasks": self._uuids(self.t1), "priority": "meh"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_malformed_and_oversized_task_lists_are_400(self):
        response = self._post({"tasks": ["nope"], "priority": "low"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        response = self._post(
            {
                "tasks": [str(uuid_module.uuid4()) for _ in range(1001)],
                "priority": "low",
            }
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_archived_project_is_403(self):
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        response = self._post({"tasks": self._uuids(self.t1), "priority": "low"})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_outsider_gets_404(self):
        response = self._post(
            {"tasks": self._uuids(self.t1), "priority": "low"}, user=self.outsider
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_anonymous_is_rejected(self):
        payload = {"tasks": self._uuids(self.t1), "priority": "low"}
        response = self.client.post(self.url, self._body(payload), format="json")
        self.assertIn(
            response.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )


class BulkAnswerTests(BulkTestsBase):
    """A lot answers the tasks it changed, and only those."""

    def test_a_task_already_as_asked_is_left_out_of_the_answer(self):
        self.t1.priority = "high"
        self.t1.save(update_fields=["priority"])
        response = self._post(
            {"tasks": self._uuids(self.t1, self.t2), "priority": "high"}
        )
        self.assertEqual([task["title"] for task in response.data], ["t2"])

    def test_a_replayed_lot_answers_an_empty_list(self):
        payload = {"tasks": self._uuids(self.t1, self.t2), "priority": "high"}
        self._post(payload)
        again = self._post(payload)
        self.assertEqual(again.status_code, status.HTTP_200_OK)
        self.assertEqual(again.data, [])


class BulkUnassignScopeTests(BulkTestsBase):
    """Who may be named in ``unassign``: a user the project reaches, or one
    who left it and still holds a task. Anyone else answers like an id that
    does not exist."""

    def _unassign(self, user_id):
        return self._post({"tasks": self._uuids(self.t1), "unassign": [user_id]})

    def test_a_user_outside_the_project_answers_like_an_unknown_one(self):
        absent = User.objects.order_by("-pk").first().pk + 1000
        outsider = self._unassign(self.outsider.pk)
        unknown = self._unassign(absent)
        self.assertEqual(outsider.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            outsider.content.replace(str(self.outsider.pk).encode(), b"<pk>"),
            unknown.content.replace(str(absent).encode(), b"<pk>"),
        )

    def test_a_member_who_left_while_assigned_can_still_be_unassigned(self):
        self.t1.assignees.add(self.member)
        self.membership.left_at = timezone.now()
        self.membership.save(update_fields=["left_at"])

        response = self._post(
            {"tasks": self._uuids(self.t1), "unassign": [self.member.pk]},
            user=self.admin,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(self.t1.assignees.exists())


class BulkRaceTests(BulkTestsBase):
    """A task changed by someone else between the read of a lot and the lock
    of its service still refuses the lot whole. Each test runs the other
    writer just before the service, where the service can only skip."""

    def _racing(self, service, other_writer):
        target = f"workspace.projects.views.tasks.{service.__name__}"

        def run(*args, **kwargs):
            other_writer()
            return service(*args, **kwargs)

        return mock.patch(target, side_effect=run)

    def _delete_t2(self):
        self.project.tasks.filter(pk=self.t2.pk).delete()

    def test_a_task_deleted_meanwhile_refuses_a_move(self):
        todo = self.project.statuses.get(name="To do")
        with self._racing(move_tasks, self._delete_t2):
            response = self.client_post(
                "move", self._uuids(self.t1, self.t2), {"status": str(todo.uuid)}
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(str(self.t2.uuid), response.data["uuids"][0])
        self.t1.refresh_from_db()
        self.assertNotEqual(self.t1.status, todo)

    def test_a_task_deleted_meanwhile_refuses_an_edit(self):
        with self._racing(bulk_update_tasks, self._delete_t2):
            response = self.client_post(
                "edit", self._uuids(self.t1, self.t2), {"priority": "urgent"}
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.priority, "medium")

    def test_a_start_date_moved_meanwhile_refuses_an_edit(self):
        def start_later():
            self.project.tasks.filter(pk=self.t2.pk).update(
                start_date=datetime.date(2030, 6, 1)
            )

        with self._racing(bulk_update_tasks, start_later):
            response = self.client_post(
                "edit", self._uuids(self.t1, self.t2), {"due_date": "2030-01-15"}
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        (refusal,) = response.data["data"]["due_date"]
        self.assertIn(str(self.t2.uuid), refusal)
        self.t1.refresh_from_db()
        self.assertIsNone(self.t1.due_date)

    def test_a_task_deleted_meanwhile_refuses_a_delete(self):
        with self._racing(delete_tasks, self._delete_t2):
            response = self.client_post("delete", self._uuids(self.t1, self.t2))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(self.project.tasks.filter(pk=self.t1.pk).exists())

    def test_a_task_deleted_meanwhile_refuses_a_reorder(self):
        backlog = self.project.statuses.get(name="Backlog")
        self.client.force_authenticate(self.member)
        with self._racing(reorder_tasks, self._delete_t2):
            response = self.client.post(
                f"/api/v1/projects/{self.project.uuid}/tasks/reorder",
                {
                    "status": str(backlog.uuid),
                    "uuids": self._uuids(self.t3, self.t2, self.t1),
                },
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        titles = list(
            self.project.tasks.filter(status=backlog)
            .order_by("position")
            .values_list("title", flat=True)
        )
        self.assertEqual(titles[0], "t1")

    def client_post(self, action, uuids, data=None):
        self.client.force_authenticate(self.member)
        body = {"action": action, "uuids": uuids}
        if data is not None:
            body["data"] = data
        return self.client.post(self.url, body, format="json")


class BulkDeleteTests(BulkTestsBase):
    def test_deletes_the_selection_with_one_event_each(self):
        response = self._delete({"tasks": self._uuids(self.t1, self.t3)})

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(
            list(self.project.tasks.values_list("title", flat=True)), ["t2"]
        )
        deleted = TaskEvent.objects.filter(
            project=self.project, type=TaskEvent.Type.DELETED
        )
        self.assertEqual(
            sorted(deleted.values_list("task_title", flat=True)), ["t1", "t3"]
        )
        self.assertTrue(all(ev.actor == self.member for ev in deleted))

    def test_an_unknown_or_foreign_task_refuses_the_whole_lot(self):
        other = create_project(self.admin, name="Other")
        foreign = create_task(other, self.admin, title="foreign")
        absent = uuid_module.uuid4()

        response = self._delete(
            {"tasks": [*self._uuids(self.t1, foreign), str(absent)]}
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(len(response.data["uuids"]), 2)
        self.assertTrue(self.project.tasks.filter(pk=self.t1.pk).exists())
        self.assertTrue(other.tasks.filter(pk=foreign.pk).exists())

    def test_deleting_the_same_selection_twice_refuses_the_second_time(self):
        """A delete replayed after it landed names rows that are gone: the
        client drops them from its selection rather than retrying."""
        self._delete({"tasks": self._uuids(self.t1)})
        again = self._delete({"tasks": self._uuids(self.t1)})
        self.assertEqual(again.status_code, status.HTTP_400_BAD_REQUEST)

    def test_oversized_list_is_400(self):
        response = self._delete(
            {"tasks": [str(uuid_module.uuid4()) for _ in range(1001)]}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_archived_project_is_403(self):
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        response = self._delete({"tasks": self._uuids(self.t1)})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(self.project.tasks.filter(pk=self.t1.pk).exists())

    def test_outsider_gets_404(self):
        response = self._delete({"tasks": self._uuids(self.t1)}, user=self.outsider)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(self.project.tasks.filter(pk=self.t1.pk).exists())


class BulkActionFlagTests(BulkTestsBase):
    def test_selection_actions_are_flagged_bulk(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(
            "/api/v1/projects/available-actions",
            {"uuids": self._uuids(self.t1)},
            format="json",
        )
        by_id = {a["id"]: a for a in response.data[str(self.t1.uuid)]}
        for action_id in (
            "move",
            "assign",
            "set_due",
            "set_labels",
            "set_priority",
            "delete",
        ):
            self.assertTrue(by_id[action_id]["bulk"], action_id)
        for action_id in ("edit", "comment", "attach", "link"):
            self.assertFalse(by_id[action_id]["bulk"], action_id)

    def test_added_member_can_be_bulk_assigned(self):
        extra = User.objects.create_user(
            username="extra1", email="extra1@test.com", password="pass123"
        )
        add_member(self.project, extra)
        response = self._post({"tasks": self._uuids(self.t1), "assign": [extra.pk]})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(list(self.t1.assignees.all()), [extra])


class BulkServiceTests(BulkTestsBase):
    def _more_tasks(self, count):
        return [
            create_task(self.project, self.admin, title=f"extra {i}")
            for i in range(count)
        ]

    def _queries(self, fn):
        with CaptureQueriesContext(connection) as ctx:
            fn()
        return len(ctx.captured_queries)

    def test_bulk_assign_query_count_does_not_grow_with_the_selection(self):
        tasks = self._more_tasks(10)

        def assign(selection):
            return self._queries(
                lambda: bulk_update_tasks(
                    self.project,
                    self._uuids(*selection),
                    actor=self.admin,
                    assign=[self.member],
                )
            )

        # Two tasks at least: a single one takes the per-task notification
        # path. The first run warms the settings cache.
        assign(tasks[:2])
        self.assertEqual(assign(tasks[2:4]), assign(tasks[4:]))
        for task in tasks:
            self.assertEqual(self._events(task, TaskEvent.Type.ASSIGNED).count(), 1)
            self.assertTrue(task.watchers.filter(user=self.member).exists())

    def test_bulk_assign_keeps_a_muted_watch_muted(self):
        TaskWatcher.objects.create(task=self.t1, user=self.member, muted=True)
        bulk_update_tasks(
            self.project,
            self._uuids(self.t1, self.t2),
            actor=self.admin,
            assign=[self.member],
        )
        self.assertTrue(TaskWatcher.objects.get(task=self.t1, user=self.member).muted)
        self.assertFalse(TaskWatcher.objects.get(task=self.t2, user=self.member).muted)

    def test_bulk_assign_skips_the_watch_of_a_user_who_opted_out(self):
        set_setting(self.member, "projects", "auto_watch", False)
        bulk_update_tasks(
            self.project, self._uuids(self.t1), actor=self.admin, assign=[self.member]
        )
        self.assertFalse(TaskWatcher.objects.filter(user=self.member).exists())

    def test_bulk_delete_query_count_does_not_grow_with_the_selection(self):
        few = self._queries(
            lambda: delete_tasks(self.project, self._uuids(self.t1), actor=self.admin)
        )
        many = self._more_tasks(6)
        more = self._queries(
            lambda: delete_tasks(self.project, self._uuids(*many), actor=self.admin)
        )
        self.assertEqual(few, more)
        self.assertEqual(
            TaskEvent.objects.filter(
                project=self.project, type=TaskEvent.Type.DELETED
            ).count(),
            7,
        )

    def test_bulk_delete_reads_no_project_per_unlinked_file(self):
        tasks = self._more_tasks(3)
        doc = tree.create_file(
            self.admin,
            "spec.md",
            content=SimpleUploadedFile("spec.md", b"hi", content_type="text/plain"),
        )
        for task in tasks:
            link_files(self.admin, task, [doc])

        with CaptureQueriesContext(connection) as ctx:
            delete_tasks(self.project, self._uuids(*tasks), actor=self.admin)

        project_reads = [
            q["sql"]
            for q in ctx.captured_queries
            if q["sql"].startswith("SELECT") and 'FROM "projects_project"' in q["sql"]
        ]
        self.assertEqual(project_reads, [])

    def test_bulk_delete_revokes_the_shares_its_links_created(self):
        doc = tree.create_file(
            self.admin,
            "spec.md",
            content=SimpleUploadedFile("spec.md", b"hi", content_type="text/plain"),
        )
        link_files(self.admin, self.t1, [doc])
        link_files(self.admin, self.t2, [doc])

        delete_tasks(self.project, self._uuids(self.t1, self.t2), actor=self.admin)

        self.assertFalse(TaskFileLink.objects.exists())
        self.assertFalse(FileShare.objects.exists())
        unlinked = TaskEvent.objects.filter(type=TaskEvent.Type.FILE_UNLINKED)
        self.assertEqual(
            sorted(unlinked.values_list("task_title", flat=True)), ["t1", "t2"]
        )
        self.assertEqual(
            list(self.project.tasks.values_list("title", flat=True)), ["t3"]
        )
