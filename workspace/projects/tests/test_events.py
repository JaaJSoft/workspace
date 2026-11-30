from django.test import TestCase

from workspace.projects.models import Project, Sprint, TaskEvent, TaskStatus
from workspace.projects.services.events import (
    events_for_project,
    move_event_type,
    record_task_event,
    serialize_task_event,
)
from workspace.projects.services.projects import create_project
from workspace.projects.services.sprints import assign_tasks_to_sprint, complete_sprint
from workspace.projects.services.statuses import delete_status
from workspace.projects.services.tasks import (
    change_task_status,
    create_task,
    delete_task,
    move_tasks,
    reorder_tasks,
)
from workspace.projects.tests.base import ProjectTestMixin


class TaskEventModelTests(ProjectTestMixin, TestCase):
    def test_event_row_with_snapshots(self):
        event = TaskEvent.objects.create(
            project=self.project,
            task=None,
            task_title="Ship the launch page",
            actor=self.admin,
            type=TaskEvent.Type.MOVED,
            from_status="To do",
            to_status="In progress",
        )
        event.refresh_from_db()
        self.assertEqual(event.project, self.project)
        self.assertIsNone(event.task)
        self.assertEqual(event.task_title, "Ship the launch page")
        self.assertEqual(event.type, TaskEvent.Type.MOVED)
        self.assertEqual(event.icon, "move-right")
        self.assertEqual(event.short_label, "Task moved")

    def test_icon_and_label_cover_all_types(self):
        for event_type in TaskEvent.Type:
            event = TaskEvent(type=event_type, task_title="x")
            self.assertTrue(event.icon)
            self.assertTrue(event.short_label)

    def test_ordering_newest_first(self):
        first = TaskEvent.objects.create(
            project=self.project, task_title="a", type=TaskEvent.Type.CREATED
        )
        second = TaskEvent.objects.create(
            project=self.project, task_title="b", type=TaskEvent.Type.CREATED
        )
        self.assertEqual(list(TaskEvent.objects.all()), [second, first])


class RecordTaskEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.task = create_task(self.project, self.admin, title="Write docs")
        TaskEvent.objects.all().delete()

    def test_record_snapshots_titles_and_status_names(self):
        event = record_task_event(
            self.task,
            type=TaskEvent.Type.MOVED,
            actor=self.member,
            from_status=self.todo,
            to_status=self.done,
        )
        event.refresh_from_db()
        self.assertEqual(event.project, self.project)
        self.assertEqual(event.task, self.task)
        self.assertEqual(event.task_title, "Write docs")
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.from_status, "To do")
        self.assertEqual(event.to_status, "Done")

    def test_record_snapshots_status_categories(self):
        event = record_task_event(
            self.task,
            type=TaskEvent.Type.COMPLETED,
            from_status=self.todo,
            to_status=self.done,
        )
        event.refresh_from_db()
        self.assertEqual(event.from_category, TaskStatus.Category.ACTIVE)
        self.assertEqual(event.to_category, TaskStatus.Category.DONE)

    def test_record_without_statuses_leaves_blank(self):
        event = record_task_event(
            self.task, type=TaskEvent.Type.DELETED, actor=self.admin
        )
        self.assertEqual(event.from_status, "")
        self.assertEqual(event.to_status, "")
        self.assertEqual(event.from_category, "")
        self.assertEqual(event.to_category, "")

    def test_move_event_type_done_maps_to_completed(self):
        self.assertEqual(move_event_type(self.done), TaskEvent.Type.COMPLETED)
        self.assertEqual(move_event_type(self.todo), TaskEvent.Type.MOVED)

    def test_events_for_project_scopes_and_limits(self):
        from workspace.projects.services.projects import create_project

        other = create_project(self.admin, name="Other")
        other_task = create_task(other, self.admin, title="Elsewhere")
        TaskEvent.objects.all().delete()
        for _ in range(3):
            record_task_event(self.task, type=TaskEvent.Type.MOVED, actor=None)
        record_task_event(other_task, type=TaskEvent.Type.CREATED, actor=None)

        events = list(events_for_project(self.admin, self.project, limit=2))
        self.assertEqual(len(events), 2)
        self.assertTrue(all(e.project_id == self.project.uuid for e in events))

    def test_events_for_project_drop_a_link_to_a_hidden_project(self):
        from workspace.projects.services.links import create_link
        from workspace.projects.services.projects import create_project

        secret = create_project(self.admin, name="Secret")
        hidden = create_task(secret, self.admin, title="Hidden")
        create_link(hidden, self.task, "blocks", actor=self.admin)

        def link_events(user):
            return [
                e
                for e in events_for_project(user, self.project, limit=50)
                if e.type == TaskEvent.Type.LINKED
            ]

        self.assertEqual(link_events(self.member), [])
        self.assertEqual(len(link_events(self.admin)), 1)


class CreateTaskEventTests(ProjectTestMixin, TestCase):
    def test_create_task_records_created_event(self):
        task = create_task(self.project, self.admin, title="New landing page")
        event = TaskEvent.objects.get(task=task)
        self.assertEqual(event.type, TaskEvent.Type.CREATED)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.task_title, "New landing page")
        self.assertEqual(event.to_status, "Backlog")
        self.assertEqual(event.from_status, "")

    def test_create_snapshots_the_estimate_the_task_was_born_with(self):
        from decimal import Decimal

        task = create_task(
            self.project, self.admin, title="Sized", estimate=Decimal("3.5")
        )
        event = TaskEvent.objects.get(task=task, type=TaskEvent.Type.CREATED)
        self.assertEqual(event.to_value, "3.5")
        unsized = create_task(self.project, self.admin, title="Unsized")
        self.assertEqual(
            TaskEvent.objects.get(task=unsized, type=TaskEvent.Type.CREATED).to_value,
            "",
        )

    def test_create_directly_in_done_still_records_created(self):
        done = self.project.statuses.get(name="Done")
        task = create_task(self.project, self.admin, title="Hotfix", status=done)
        event = TaskEvent.objects.get(task=task)
        self.assertEqual(event.type, TaskEvent.Type.CREATED)
        self.assertEqual(event.to_status, "Done")
        self.assertIsNotNone(task.completed_at)


class StatusChangeEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.task = create_task(
            self.project, self.admin, title="Ship it", status=self.todo
        )
        TaskEvent.objects.all().delete()

    def test_move_to_active_column_records_moved(self):
        in_progress = self.project.statuses.get(name="In progress")
        change_task_status(self.task, in_progress, actor=self.member)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.MOVED)
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.from_status, "To do")
        self.assertEqual(event.to_status, "In progress")

    def test_move_to_done_records_completed(self):
        change_task_status(self.task, self.done, actor=self.admin)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.COMPLETED)

    def test_api_status_patch_records_event_with_actor(self):
        self.client.force_login(self.member)
        resp = self.client.patch(
            f"/api/v1/projects/tasks/{self.task.uuid}",
            {"status": str(self.done.uuid)},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.COMPLETED)
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.from_status, "To do")

    def test_patch_without_status_change_records_update_not_move(self):
        self.client.force_login(self.member)
        resp = self.client.patch(
            f"/api/v1/projects/tasks/{self.task.uuid}",
            {"title": "Ship it soon"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.UPDATED)
        self.assertEqual(event.actor, self.member)


class DeleteTaskEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Old idea")
        TaskEvent.objects.all().delete()

    def test_delete_task_records_event_with_surviving_snapshot(self):
        delete_task(self.task, actor=self.admin)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.DELETED)
        self.assertIsNone(event.task)  # FK nulled by the delete
        self.assertEqual(event.task_title, "Old idea")
        self.assertEqual(event.actor, self.admin)

    def test_api_delete_records_event(self):
        self.client.force_login(self.admin)
        resp = self.client.delete(f"/api/v1/projects/tasks/{self.task.uuid}")
        self.assertEqual(resp.status_code, 204)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.DELETED)
        self.assertEqual(event.actor, self.admin)


class ReorderEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.task = create_task(
            self.project, self.admin, title="Drag me", status=self.todo
        )
        TaskEvent.objects.all().delete()

    def test_cross_column_drop_records_completed(self):
        reorder_tasks(self.project, self.done, [self.task.uuid], actor=self.member)
        event = TaskEvent.objects.get()
        self.assertEqual(event.type, TaskEvent.Type.COMPLETED)
        self.assertEqual(event.actor, self.member)
        self.assertEqual(event.from_status, "To do")
        self.assertEqual(event.to_status, "Done")

    def test_in_column_shuffle_records_nothing(self):
        other = create_task(
            self.project, self.admin, title="Neighbor", status=self.todo
        )
        TaskEvent.objects.all().delete()
        reorder_tasks(
            self.project,
            self.todo,
            [other.uuid, self.task.uuid],
            actor=self.admin,
        )
        self.assertEqual(TaskEvent.objects.count(), 0)

    def test_replay_is_idempotent_for_events(self):
        reorder_tasks(self.project, self.done, [self.task.uuid], actor=self.admin)
        reorder_tasks(self.project, self.done, [self.task.uuid], actor=self.admin)
        self.assertEqual(TaskEvent.objects.count(), 1)


class EstimateEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Sized")

    def _event(self, from_value="", to_value=""):
        return record_task_event(
            self.task,
            type=TaskEvent.Type.ESTIMATED,
            actor=self.admin,
            from_value=from_value,
            to_value=to_value,
        )

    def test_record_stores_value_snapshots(self):
        event = self._event(from_value="3", to_value="5")
        event.refresh_from_db()
        self.assertEqual(event.from_value, "3")
        self.assertEqual(event.to_value, "5")
        self.assertEqual(event.icon, "ruler")
        self.assertEqual(event.short_label, "Estimate changed")

    def test_serialized_label_names_the_change(self):
        cases = [
            ("3", "5", "Estimate changed: 3 → 5"),
            ("", "5", "Estimate set to 5"),
            ("3", "", "Estimate removed"),
            ("", "", "Estimate changed"),
        ]
        for from_value, to_value, label in cases:
            event = self._event(from_value=from_value, to_value=to_value)
            self.assertEqual(serialize_task_event(event)["label"], label)

    def test_other_event_labels_are_untouched(self):
        event = record_task_event(
            self.task, type=TaskEvent.Type.UPDATED, actor=self.admin
        )
        self.assertEqual(serialize_task_event(event)["label"], "Task updated")


class EpicEventTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.task = create_task(self.project, self.admin, title="Grouped")

    def _event(self, from_value="", to_value=""):
        return record_task_event(
            self.task,
            type=TaskEvent.Type.EPIC,
            actor=self.admin,
            from_value=from_value,
            to_value=to_value,
        )

    def test_record_stores_name_snapshots(self):
        event = self._event(from_value="Launch", to_value="Polish")
        event.refresh_from_db()
        self.assertEqual(event.from_value, "Launch")
        self.assertEqual(event.to_value, "Polish")
        self.assertEqual(event.icon, "layers")
        self.assertEqual(event.short_label, "Epic changed")

    def test_record_survives_max_length_epic_names(self):
        # Epic names go to 100 chars; the value snapshots must hold them.
        long_name = "x" * 100
        event = self._event(from_value=long_name, to_value=long_name)
        event.refresh_from_db()
        self.assertEqual(event.from_value, long_name)

    def test_serialized_label_names_the_change(self):
        cases = [
            ("Launch", "Polish", "Epic changed: Launch → Polish"),
            ("", "Launch", "Epic set to Launch"),
            ("Launch", "", "Epic removed"),
            ("", "", "Epic changed"),
        ]
        for from_value, to_value, label in cases:
            event = self._event(from_value=from_value, to_value=to_value)
            self.assertEqual(serialize_task_event(event)["label"], label)


class BulkEventTrailTests(ProjectTestMixin, TestCase):
    """The whole trail the services acting on several tasks leave, in order."""

    def setUp(self):
        super().setUp()
        self.scrum = create_project(
            self.admin, name="Rocket", project_type=Project.Type.SCRUM
        )
        self.backlog = self.scrum.statuses.get(name="Backlog")
        self.todo = self.scrum.statuses.get(name="To do")
        self.done = self.scrum.statuses.get(name="Done")
        self.running = self.scrum.sprints.create(name="S1", state=Sprint.State.ACTIVE)
        self.planned = self.scrum.sprints.create(name="S2")

    def _task(self, title, project=None, **kwargs):
        return create_task(project or self.scrum, self.admin, title=title, **kwargs)

    def _trail(self, project=None):
        """Every event, oldest first; what they all share is checked here."""
        project = project or self.scrum
        trail = []
        events = TaskEvent.objects.select_related("task").order_by("created_at", "uuid")
        for event in events:
            self.assertEqual(event.project_id, project.pk)
            self.assertEqual(event.actor_id, self.member.pk)
            self.assertEqual(
                (event.task_title, event.task_number),
                (event.task.title, event.task.number),
            )
            trail.append(
                (
                    event.task_title,
                    event.type,
                    event.from_status,
                    event.from_category,
                    event.to_status,
                    event.to_category,
                    event.from_value,
                    event.to_value,
                    event.from_ref,
                    event.to_ref,
                )
            )
        return trail

    def _moved(self, title, source, target, type=TaskEvent.Type.MOVED):
        return (
            title,
            type,
            source.name,
            source.category,
            target.name,
            target.category,
            "",
            "",
            None,
            None,
        )

    def _sprint(self, title, left, joined):
        return (
            title,
            TaskEvent.Type.SPRINT,
            "",
            "",
            "",
            "",
            left.name if left else "",
            joined.name if joined else "",
            left.pk if left else None,
            joined.pk if joined else None,
        )

    def test_move_tasks_onto_the_board(self):
        loose = self._task("Loose")
        later = self._task("Later", sprint=self.planned)
        TaskEvent.objects.all().delete()

        move_tasks(self.scrum, self.todo, [later.uuid, loose.uuid], actor=self.member)

        self.assertEqual(
            self._trail(),
            [
                self._moved("Loose", self.backlog, self.todo),
                self._moved("Later", self.backlog, self.todo),
                self._sprint("Loose", None, self.running),
                self._sprint("Later", self.planned, self.running),
            ],
        )

    def test_reorder_tasks_across_columns(self):
        loose = self._task("Loose")
        later = self._task("Later", sprint=self.planned)
        TaskEvent.objects.all().delete()

        reorder_tasks(
            self.scrum, self.todo, [later.uuid, loose.uuid], actor=self.member
        )

        self.assertEqual(
            self._trail(),
            [
                self._moved("Later", self.backlog, self.todo),
                self._moved("Loose", self.backlog, self.todo),
                self._sprint("Later", self.planned, self.running),
                self._sprint("Loose", None, self.running),
            ],
        )

    def test_change_task_status_onto_the_board(self):
        loose = self._task("Loose")
        TaskEvent.objects.all().delete()

        change_task_status(loose, self.todo, actor=self.member)

        self.assertEqual(
            self._trail(),
            [
                self._moved("Loose", self.backlog, self.todo),
                self._sprint("Loose", None, self.running),
            ],
        )

    def test_complete_sprint_back_to_the_backlog(self):
        self._task("Started", status=self.todo, sprint=self.running)
        self._task("Finished", status=self.done, sprint=self.running)
        self._task("Pending", sprint=self.running)
        TaskEvent.objects.all().delete()

        complete_sprint(self.running, actor=self.member)

        self.assertEqual(
            self._trail(),
            [
                self._moved("Started", self.todo, self.backlog),
                self._sprint("Started", self.running, None),
                self._sprint("Pending", self.running, None),
            ],
        )

    def test_complete_sprint_into_the_next_one(self):
        self._task("Started", status=self.todo, sprint=self.running)
        self._task("Finished", status=self.done, sprint=self.running)
        self._task("Pending", sprint=self.running)
        TaskEvent.objects.all().delete()

        complete_sprint(self.running, move_to=self.planned, actor=self.member)

        self.assertEqual(
            self._trail(),
            [
                self._sprint("Started", self.running, self.planned),
                self._sprint("Pending", self.running, self.planned),
            ],
        )

    def test_assign_to_the_running_sprint(self):
        loose = self._task("Loose")
        later = self._task("Later", status=self.todo, sprint=self.planned)
        TaskEvent.objects.all().delete()

        assign_tasks_to_sprint(
            self.scrum, self.running, [later.uuid, loose.uuid], actor=self.member
        )

        self.assertEqual(
            self._trail(),
            [
                self._sprint("Loose", None, self.running),
                self._sprint("Later", self.planned, self.running),
                self._moved("Loose", self.backlog, self.todo),
            ],
        )

    def test_delete_status_moving_its_tasks(self):
        todo = self.project.statuses.get(name="To do")
        done = self.project.statuses.get(name="Done")
        self._task("First", project=self.project, status=todo)
        self._task("Second", project=self.project, status=todo)
        TaskEvent.objects.all().delete()

        delete_status(todo, move_to=done, actor=self.member)

        completed = TaskEvent.Type.COMPLETED
        self.assertEqual(
            self._trail(self.project),
            [
                self._moved("First", todo, done, completed),
                self._moved("Second", todo, done, completed),
            ],
        )
