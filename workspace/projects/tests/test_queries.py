from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from workspace.projects.models import (
    Project,
    ProjectMember,
    Task,
    TaskEvent,
    TaskStatus,
)
from workspace.projects.queries import (
    assigned_open_tasks,
    get_project_role,
    project_roles,
    project_users,
    user_project_ids,
    visible_task_events_q,
)
from workspace.projects.services.links import create_link
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task

User = get_user_model()


class UserProjectIdsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin1", email="admin1@test.com", password="pass123"
        )
        self.member = User.objects.create_user(
            username="member1", email="member1@test.com", password="pass123"
        )
        self.outsider = User.objects.create_user(
            username="outsider1", email="outsider1@test.com", password="pass123"
        )
        self.project = Project.objects.create(name="Website", created_by=self.admin)
        ProjectMember.objects.create(
            project=self.project, user=self.admin, role=ProjectMember.Role.ADMIN
        )
        ProjectMember.objects.create(project=self.project, user=self.member)

    def test_active_member_sees_project(self):
        self.assertIn(self.project.uuid, list(user_project_ids(self.member)))

    def test_outsider_sees_nothing(self):
        self.assertEqual(list(user_project_ids(self.outsider)), [])

    def test_departed_member_excluded(self):
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertEqual(list(user_project_ids(self.member)), [])

    def test_group_member_sees_project(self):
        group = Group.objects.create(name="devs")
        self.outsider.groups.add(group)
        self.project.groups.add(group)
        self.assertIn(self.project.uuid, list(user_project_ids(self.outsider)))

    def test_any_attached_group_grants_access(self):
        devs = Group.objects.create(name="devs")
        design = Group.objects.create(name="design")
        self.outsider.groups.add(design)
        self.project.groups.add(devs, design)
        self.assertIn(self.project.uuid, list(user_project_ids(self.outsider)))

    def test_user_in_two_attached_groups_sees_project_once(self):
        devs = Group.objects.create(name="devs")
        design = Group.objects.create(name="design")
        self.outsider.groups.add(devs, design)
        self.project.groups.add(devs, design)
        ids = list(user_project_ids(self.outsider))
        self.assertEqual(ids.count(self.project.uuid), 1)

    def test_role_admin_filter(self):
        self.assertIn(
            self.project.uuid, list(user_project_ids(self.admin, role="admin"))
        )
        self.assertEqual(list(user_project_ids(self.member, role="admin")), [])

    def test_group_access_never_grants_admin(self):
        group = Group.objects.create(name="devs")
        self.outsider.groups.add(group)
        self.project.groups.add(group)
        self.assertEqual(list(user_project_ids(self.outsider, role="admin")), [])

    def test_archived_project_still_visible(self):
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.assertIn(self.project.uuid, list(user_project_ids(self.member)))

    def test_departed_member_with_group_access_still_sees_project(self):
        group = Group.objects.create(name="devs")
        self.member.groups.add(group)
        self.project.groups.add(group)
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertIn(self.project.uuid, list(user_project_ids(self.member)))


class GetProjectRoleTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin1", email="admin1@test.com", password="pass123"
        )
        self.member = User.objects.create_user(
            username="member1", email="member1@test.com", password="pass123"
        )
        self.outsider = User.objects.create_user(
            username="outsider1", email="outsider1@test.com", password="pass123"
        )
        self.project = Project.objects.create(name="Website", created_by=self.admin)
        ProjectMember.objects.create(
            project=self.project, user=self.admin, role=ProjectMember.Role.ADMIN
        )
        ProjectMember.objects.create(project=self.project, user=self.member)

    def test_roles(self):
        self.assertEqual(get_project_role(self.admin, self.project), "admin")
        self.assertEqual(get_project_role(self.member, self.project), "member")
        self.assertIsNone(get_project_role(self.outsider, self.project))

    def test_departed_member_has_no_role(self):
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertIsNone(get_project_role(self.member, self.project))

    def test_group_grants_member_role(self):
        group = Group.objects.create(name="devs")
        self.outsider.groups.add(group)
        self.project.groups.add(group)
        self.assertEqual(get_project_role(self.outsider, self.project), "member")

    def test_any_attached_group_grants_member_role(self):
        devs = Group.objects.create(name="devs")
        design = Group.objects.create(name="design")
        self.outsider.groups.add(design)
        self.project.groups.add(devs, design)
        self.assertEqual(get_project_role(self.outsider, self.project), "member")

    def test_departed_member_with_group_access_keeps_member_role(self):
        # Group access is independent of membership rows: leaving a project
        # does not revoke the access granted by an attached auth.Group
        # (files precedent).
        group = Group.objects.create(name="devs")
        self.member.groups.add(group)
        self.project.groups.add(group)
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertEqual(get_project_role(self.member, self.project), "member")

    def test_membership_row_wins_over_group(self):
        group = Group.objects.create(name="devs")
        self.admin.groups.add(group)
        self.project.groups.add(group)
        self.assertEqual(get_project_role(self.admin, self.project), "admin")


class ProjectRolesTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner1", password="pass123")
        self.user = User.objects.create_user(username="member1", password="pass123")
        self.group = Group.objects.create(name="devs")
        self.user.groups.add(self.group)

    def _project(self, name, *, role=None, left=False, group=False):
        project = create_project(self.owner, name=name)
        if role is not None:
            ProjectMember.objects.create(
                project=project,
                user=self.user,
                role=role,
                left_at=timezone.now() if left else None,
            )
        if group:
            project.groups.add(self.group)
        return project

    def test_each_project_gets_the_role_get_project_role_gives(self):
        projects = [
            self._project("Admin", role=ProjectMember.Role.ADMIN, group=True),
            self._project("Member", role=ProjectMember.Role.MEMBER),
            self._project("Group", group=True),
            self._project(
                "Left with group", role=ProjectMember.Role.ADMIN, left=True, group=True
            ),
            self._project("Left", role=ProjectMember.Role.ADMIN, left=True),
            self._project("Elsewhere"),
        ]

        with self.assertNumQueries(2):
            roles = project_roles(self.user, projects)

        self.assertEqual(
            roles,
            {p.pk: get_project_role(self.user, p) for p in projects},
        )
        self.assertEqual(
            [roles[p.pk] for p in projects],
            ["admin", "member", "member", "member", None, None],
        )

    def test_one_query_when_every_project_has_a_membership(self):
        projects = [
            self._project(f"P{i}", role=ProjectMember.Role.MEMBER) for i in range(3)
        ]
        with self.assertNumQueries(1):
            roles = project_roles(self.user, projects)
        self.assertEqual(set(roles.values()), {"member"})

    def test_no_project_no_query(self):
        with self.assertNumQueries(0):
            self.assertEqual(project_roles(self.user, []), {})


class ProjectUsersTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin1", email="admin1@test.com", password="pass123"
        )
        self.member = User.objects.create_user(
            username="member1", email="member1@test.com", password="pass123"
        )
        self.grouper = User.objects.create_user(
            username="grouper1", email="grouper1@test.com", password="pass123"
        )
        self.outsider = User.objects.create_user(
            username="outsider1", email="outsider1@test.com", password="pass123"
        )
        self.project = Project.objects.create(name="Website", created_by=self.admin)
        ProjectMember.objects.create(
            project=self.project, user=self.admin, role=ProjectMember.Role.ADMIN
        )
        ProjectMember.objects.create(project=self.project, user=self.member)

    def _attach_group(self, *users, name="devs"):
        group = Group.objects.create(name=name)
        for user in users:
            user.groups.add(group)
        self.project.groups.add(group)
        return group

    def test_individual_members_only(self):
        self.assertEqual(
            [u.pk for u in project_users(self.project)],
            [self.admin.pk, self.member.pk],
        )

    def test_group_users_included(self):
        self._attach_group(self.grouper)
        pks = [u.pk for u in project_users(self.project)]
        self.assertIn(self.grouper.pk, pks)
        self.assertNotIn(self.outsider.pk, pks)

    def test_departed_member_excluded(self):
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertNotIn(self.member.pk, [u.pk for u in project_users(self.project)])

    def test_member_also_in_group_deduplicated(self):
        self._attach_group(self.member)
        pks = [u.pk for u in project_users(self.project)]
        self.assertEqual(pks.count(self.member.pk), 1)

    def test_user_in_two_attached_groups_included_once(self):
        self._attach_group(self.grouper, name="devs")
        self._attach_group(self.grouper, name="design")
        pks = [u.pk for u in project_users(self.project)]
        self.assertEqual(pks.count(self.grouper.pk), 1)

    def test_users_from_all_attached_groups_included(self):
        self._attach_group(self.grouper, name="devs")
        other = self._attach_group(name="design")
        self.outsider.groups.add(other)
        pks = [u.pk for u in project_users(self.project)]
        self.assertIn(self.grouper.pk, pks)
        self.assertIn(self.outsider.pk, pks)

    def test_departed_member_with_group_access_included(self):
        self._attach_group(self.member)
        ProjectMember.objects.filter(user=self.member).update(left_at=timezone.now())
        self.assertIn(self.member.pk, [u.pk for u in project_users(self.project)])

    def test_sorted_by_username_case_insensitive(self):
        # Uppercase sorts before lowercase in a raw ASCII sort, so a
        # case-sensitive implementation would put Bravo1 first.
        bravo = User.objects.create_user(
            username="Bravo1", email="bravo1@test.com", password="pass123"
        )
        self._attach_group(self.grouper, bravo)
        self.assertEqual(
            [u.username for u in project_users(self.project)],
            ["admin1", "Bravo1", "grouper1", "member1"],
        )


class AssignedOpenTasksTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin1", email="admin1@test.com", password="pass123"
        )
        self.member = User.objects.create_user(
            username="member1", email="member1@test.com", password="pass123"
        )
        self.project = create_project(self.admin, name="Website")
        ProjectMember.objects.create(project=self.project, user=self.member)
        self.today = timezone.localdate()

    def _task(self, title, *, project=None, due=None, priority=Task.Priority.MEDIUM):
        return create_task(
            project or self.project,
            self.admin,
            title=title,
            priority=priority,
            due_date=due,
            assignees=[self.member],
        )

    def test_returns_only_tasks_assigned_to_user(self):
        assigned = self._task("Assigned")
        create_task(self.project, self.admin, title="Unassigned")
        self.assertEqual(list(assigned_open_tasks(self.member)), [assigned])
        self.assertEqual(assigned.uuid, assigned_open_tasks(self.member)[0].uuid)

    def test_excludes_done_tasks(self):
        done_status = self.project.statuses.get(category=TaskStatus.Category.DONE)
        task = self._task("Finished")
        task.status = done_status
        task.save(update_fields=["status"])
        self.assertEqual(list(assigned_open_tasks(self.member)), [])

    def test_excludes_archived_projects(self):
        self._task("Old work")
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.assertEqual(list(assigned_open_tasks(self.member)), [])

    def test_excludes_projects_without_access(self):
        other = create_project(self.admin, name="Private")
        task = create_task(other, self.admin, title="Hidden")
        # Assignment can outlive membership; access is what gates visibility.
        task.assignees.add(self.member)
        self.assertEqual(list(assigned_open_tasks(self.member)), [])

    def test_ordered_by_due_date_then_priority(self):
        low_today = self._task("Low today", due=self.today, priority=Task.Priority.LOW)
        urgent_tomorrow = self._task(
            "Urgent tomorrow",
            due=self.today + timedelta(days=1),
            priority=Task.Priority.URGENT,
        )
        overdue = self._task(
            "Overdue", due=self.today - timedelta(days=2), priority=Task.Priority.MEDIUM
        )
        urgent_today = self._task(
            "Urgent today", due=self.today, priority=Task.Priority.URGENT
        )
        high_today = self._task(
            "High today", due=self.today, priority=Task.Priority.HIGH
        )
        self.assertEqual(
            list(assigned_open_tasks(self.member)),
            [overdue, urgent_today, high_today, low_today, urgent_tomorrow],
        )

    def test_null_due_dates_sort_last_by_priority(self):
        no_due_low = self._task("No due low", priority=Task.Priority.LOW)
        no_due_urgent = self._task("No due urgent", priority=Task.Priority.URGENT)
        dated = self._task(
            "Dated", due=self.today + timedelta(days=30), priority=Task.Priority.LOW
        )
        self.assertEqual(
            list(assigned_open_tasks(self.member)),
            [dated, no_due_urgent, no_due_low],
        )

    def test_no_extra_queries_for_reference_and_status(self):
        for i in range(3):
            self._task(f"Task {i}", due=self.today)
        # 1 for the accessible-project ids union + 1 for the task list;
        # reference (project.key) and status must come from the joined row.
        with self.assertNumQueries(2):
            tasks = list(assigned_open_tasks(self.member))
            for task in tasks:
                _ = task.reference
                _ = task.status.name


class VisibleTaskEventsQTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin1", password="pass123")
        self.member = User.objects.create_user(username="member1", password="pass123")
        self.project = create_project(self.admin, name="Website")
        ProjectMember.objects.create(project=self.project, user=self.member)
        self.secret = create_project(self.admin, name="Secret")
        self.task = create_task(self.project, self.admin, title="Visible")
        self.hidden = create_task(self.secret, self.admin, title="Hidden")
        create_link(self.hidden, self.task, "blocks", actor=self.admin)

    def _visible(self, user):
        return TaskEvent.objects.filter(visible_task_events_q(user))

    def test_events_of_inaccessible_projects_are_excluded(self):
        self.assertFalse(self._visible(self.member).filter(project=self.secret))

    def test_link_event_needs_the_other_ends_project(self):
        visible = self._visible(self.member)
        self.assertFalse(visible.filter(type=TaskEvent.Type.LINKED))
        self.assertTrue(visible.filter(type=TaskEvent.Type.CREATED, task=self.task))

    def test_link_event_is_visible_with_access_to_both_ends(self):
        self.assertEqual(
            self._visible(self.admin).filter(type=TaskEvent.Type.LINKED).count(), 2
        )

    def test_unresolved_link_event_is_hidden_from_everyone(self):
        TaskEvent.objects.filter(type=TaskEvent.Type.LINKED).update(
            from_ref=None, to_ref=None
        )
        self.assertFalse(self._visible(self.admin).filter(type=TaskEvent.Type.LINKED))
