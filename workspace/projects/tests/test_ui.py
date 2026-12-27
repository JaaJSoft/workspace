import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from django.utils.html import escapejs

from workspace.projects.models import Project, Task, TaskEvent
from workspace.projects.services.links import create_link
from workspace.projects.services.projects import (
    create_project,
    get_or_create_personal_project,
)
from workspace.projects.services.subtasks import create_subtask
from workspace.projects.services.tasks import create_task, delete_task
from workspace.users.services.settings import get_setting, set_setting

from .base import ProjectTestMixin


class SettingsCleanupMixin:
    def tearDown(self):
        cache.clear()
        super().tearDown()


class IndexRedirectTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_no_setting_creates_personal_project_and_redirects(self):
        self.client.force_login(self.member)
        response = self.client.get("/projects")
        personal = Project.objects.get(
            created_by=self.member, type=Project.Type.PERSONAL
        )
        self.assertRedirects(response, f"/projects/{personal.uuid}")

    def test_redirects_to_last_opened_project(self):
        set_setting(self.member, "projects", "last_project", str(self.project.uuid))
        self.client.force_login(self.member)
        response = self.client.get("/projects")
        self.assertRedirects(response, f"/projects/{self.project.uuid}")

    def test_inaccessible_last_project_falls_back_to_personal(self):
        set_setting(self.outsider, "projects", "last_project", str(self.project.uuid))
        self.client.force_login(self.outsider)
        response = self.client.get("/projects")
        personal = Project.objects.get(
            created_by=self.outsider, type=Project.Type.PERSONAL
        )
        self.assertRedirects(response, f"/projects/{personal.uuid}")

    def test_malformed_last_project_falls_back_to_personal(self):
        set_setting(self.member, "projects", "last_project", "not-a-uuid")
        self.client.force_login(self.member)
        response = self.client.get("/projects")
        personal = Project.objects.get(
            created_by=self.member, type=Project.Type.PERSONAL
        )
        self.assertRedirects(response, f"/projects/{personal.uuid}")

    def test_anonymous_redirected_to_login(self):
        response = self.client.get("/projects")
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])


class OverviewViewTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_renders_overview_with_task_counts(self):
        todo_status = self.project.statuses.get(name="To do")
        backlog_status = self.project.statuses.get(name="Backlog")
        done_status = self.project.statuses.get(name="Done")
        create_task(self.project, self.admin, title="Active", status=todo_status)
        create_task(self.project, self.admin, title="Queued", status=backlog_status)
        create_task(self.project, self.admin, title="Shipped", status=done_status)
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/ui/project.html")
        self.assertEqual(response.context["view"], "overview")
        self.assertEqual(response.context["board_count"], 1)
        self.assertEqual(response.context["backlog_count"], 1)
        self.assertEqual(response.context["done_count"], 1)
        self.assertContains(response, "Members")
        self.assertContains(response, "member1")
        self.assertContains(response, "admin1")

    def test_records_last_project(self):
        self.client.force_login(self.member)
        self.client.get(f"/projects/{self.project.uuid}")
        self.assertEqual(
            get_setting(self.member, "projects", "last_project"),
            str(self.project.uuid),
        )

    def test_partial_returns_content_wrapper(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertTemplateUsed(response, "projects/ui/partials/_content.html")
        self.assertTemplateNotUsed(response, "projects/ui/project.html")
        self.assertContains(response, 'id="project-content"')
        self.assertContains(response, 'id="overview"')

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        response = self.client.get(f"/projects/{self.project.uuid}")
        self.assertEqual(response.status_code, 404)


class BoardViewTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_renders_board_columns_without_backlog_column(self):
        todo_status = self.project.statuses.get(name="To do")
        create_task(
            self.project, self.admin, title="Fix the login flow", status=todo_status
        )
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/ui/project.html")
        self.assertContains(response, "To do")
        self.assertContains(response, "In progress")
        self.assertContains(response, "Done")
        self.assertContains(response, "Fix the login flow")
        column_names = [c["status"].name for c in response.context["columns"]]
        self.assertNotIn("Backlog", column_names)
        self.assertEqual(response.context["view"], "board")

    def test_records_last_project(self):
        self.client.force_login(self.member)
        self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertEqual(
            get_setting(self.member, "projects", "last_project"),
            str(self.project.uuid),
        )

    def test_partial_returns_content_wrapper(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertTemplateUsed(response, "projects/ui/partials/_content.html")
        self.assertTemplateNotUsed(response, "projects/ui/project.html")
        self.assertContains(response, 'id="project-content"')

    def test_board_has_shared_filter_bar(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(response, 'id="task-filters"')
        self.assertContains(response, 'x-model="filters.q"')

    def test_board_wraps_tasks_in_the_filter_swap_target(self):
        # applyFilters targets #task-collection so a filter change never
        # re-renders the filter bar (it would rebuild the open popover).
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(response, 'id="task-collection"')

    def test_board_filters_apply_server_side(self):
        todo_status = self.project.statuses.get(name="To do")
        kept = create_task(
            self.project,
            self.admin,
            title="Fix login",
            status=todo_status,
            priority="high",
        )
        dropped = create_task(
            self.project, self.admin, title="Polish styles", status=todo_status
        )
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", {"priority": "high"}
        )
        self.assertContains(response, f'data-task-uuid="{kept.uuid}"')
        self.assertNotContains(response, f'data-task-uuid="{dropped.uuid}"')

    def test_board_malformed_filter_is_400(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", {"assignee": "abc"}
        )
        self.assertEqual(response.status_code, 400)

    def test_members_data_exposes_user_ids(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertIn(
            {
                "id": self.member.pk,
                "username": "member1",
                "first_name": "",
                "last_name": "",
                "avatar_url": f"/api/v1/users/{self.member.pk}/avatar",
            },
            response.context["members_data"],
        )

    def test_statuses_data_carries_the_colour_the_filter_chip_shows(self):
        status = self.project.statuses.order_by("position").first()
        status.color = "#22c55e"
        status.save(update_fields=["color"])
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        listed = next(
            s
            for s in response.context["statuses_data"]
            if s["uuid"] == str(status.uuid)
        )
        self.assertEqual(listed["color"], "#22c55e")

    def test_members_data_includes_group_users(self):
        group = Group.objects.create(name="devs")
        grouper = get_user_model().objects.create_user(
            username="grouper1", email="grouper1@test.com", password="pass123"
        )
        grouper.groups.add(group)
        self.project.groups.add(group)
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        ids = [m["id"] for m in response.context["members_data"]]
        self.assertIn(grouper.pk, ids)

    def test_content_swap_skips_the_page_only_pickers_data(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("members_data", response.context)

    def test_content_swap_carries_the_current_columns(self):
        # The new-task dialog sits outside the swap and lists them.
        self.project.statuses.create(name="Review", category="active", position=9)
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertContains(response, 'id="statuses-data"')
        self.assertIn("Review", [s["name"] for s in response.context["statuses_data"]])

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertEqual(response.status_code, 404)

    def test_board_cards_show_the_task_reference(self):
        task = create_task(
            self.project,
            self.admin,
            title="Referenced",
            status=self.project.statuses.get(name="To do"),
        )
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(resp, f"{self.project.key}-{task.number}")

    def test_board_cards_show_the_checklist_progress(self):
        task = create_task(
            self.project,
            self.admin,
            title="With checklist",
            status=self.project.statuses.get(name="To do"),
        )
        done = create_subtask(task, "done item")
        done.done = True
        done.save(update_fields=["done"])
        create_subtask(task, "open item")
        create_subtask(task, "another open item")
        self.client.force_login(self.member)
        resp = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(resp, "1/3")

    def test_board_cards_without_checklist_have_no_counter(self):
        create_task(
            self.project,
            self.admin,
            title="Plain task",
            status=self.project.statuses.get(name="To do"),
        )
        self.client.force_login(self.member)
        resp = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertNotContains(resp, "square-check-big")


class BoardDoneRetentionTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.done = self.project.statuses.get(name="Done")

    def _set_retention(self, days):
        self.project.done_retention_days = days
        self.project.save(update_fields=["done_retention_days"])

    def _make_done_task(self, title, completed_days_ago):
        task = create_task(self.project, self.admin, title=title, status=self.done)
        Task.objects.filter(pk=task.pk).update(
            completed_at=timezone.now() - timedelta(days=completed_days_ago)
        )
        return task

    def _board(self):
        self.client.force_login(self.member)
        return self.client.get(f"/projects/{self.project.uuid}/board")

    def test_all_done_tasks_visible_without_retention(self):
        self._make_done_task("Ancient win", 400)
        self.assertContains(self._board(), "Ancient win")

    def test_done_task_older_than_retention_is_hidden(self):
        self._set_retention(7)
        self._make_done_task("Old news", 8)
        self.assertNotContains(self._board(), "Old news")

    def test_recent_done_task_stays_visible(self):
        self._set_retention(7)
        self._make_done_task("Fresh win", 2)
        self.assertContains(self._board(), "Fresh win")

    def test_done_task_without_completed_at_stays_visible(self):
        self._set_retention(7)
        task = create_task(
            self.project, self.admin, title="No timestamp", status=self.done
        )
        Task.objects.filter(pk=task.pk).update(completed_at=None)
        self.assertContains(self._board(), "No timestamp")

    def test_active_tasks_unaffected_by_retention(self):
        self._set_retention(1)
        todo = self.project.statuses.get(name="To do")
        create_task(self.project, self.admin, title="Still doing", status=todo)
        self.assertContains(self._board(), "Still doing")

    def test_hidden_count_shown_in_done_column(self):
        self._set_retention(7)
        self._make_done_task("Old one", 10)
        self._make_done_task("Old two", 20)
        self._make_done_task("Recent", 1)
        response = self._board()
        done_column = next(
            c for c in response.context["columns"] if c["status"].pk == self.done.pk
        )
        self.assertEqual(done_column["hidden_count"], 2)
        self.assertContains(response, "2 hidden")

    def test_no_hidden_counter_when_nothing_is_hidden(self):
        self._set_retention(7)
        self._make_done_task("Recent", 1)
        response = self._board()
        done_column = next(
            c for c in response.context["columns"] if c["status"].pk == self.done.pk
        )
        self.assertEqual(done_column["hidden_count"], 0)
        self.assertNotContains(response, 'data-lucide="eye-off"')


class BacklogViewTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_renders_backlog(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/ui/project.html")
        self.assertEqual(response.context["view"], "backlog")

    def test_backlog_has_filter_bar_and_bulk_toolbar(self):
        create_task(self.project, self.admin, title="Queued work")
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertContains(response, 'id="task-filters"')
        self.assertContains(response, "Send to board")
        self.assertContains(response, 'x-model="filters.q"')
        self.assertContains(response, "toggleSelectAll()")
        self.assertContains(response, "data-bulk-toolbar")
        for action_id in (
            "move",
            "assign",
            "set_labels",
            "set_priority",
            "set_due",
            "delete",
        ):
            self.assertContains(response, f"bulkCan('{action_id}')")

    def test_backlog_filters_apply_server_side(self):
        label = self.project.labels.create(name="Bug", color="#ff0000")
        kept = create_task(
            self.project,
            self.admin,
            title="Fix Login",
            priority="high",
            assignees=[self.member],
            labels=[label],
        )
        dropped = create_task(self.project, self.admin, title="Polish styles")
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog",
            {"priority": "high", "assignee": str(self.member.pk)},
        )
        self.assertContains(response, f'data-task-uuid="{kept.uuid}"')
        self.assertNotContains(response, f'data-task-uuid="{dropped.uuid}"')

    def test_backlog_search_filters_server_side(self):
        kept = create_task(self.project, self.admin, title="Fix login flow")
        dropped = create_task(self.project, self.admin, title="Polish styles")
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog", {"q": "login"}
        )
        self.assertContains(response, f'data-task-uuid="{kept.uuid}"')
        self.assertNotContains(response, f'data-task-uuid="{dropped.uuid}"')

    def test_backlog_no_match_shows_filtered_empty_state(self):
        create_task(self.project, self.admin, title="Queued work")
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog", {"priority": "urgent"}
        )
        self.assertContains(response, "No tasks match the current filters.")
        self.assertNotContains(response, "The backlog is empty.")
        # The filter swap target must exist even with zero matching rows,
        # or the next applyFilters has nothing to swap back into.
        self.assertContains(response, 'id="task-collection"')

    def test_backlog_malformed_filter_uuid_is_400(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog", {"label": "not-a-uuid"}
        )
        self.assertEqual(response.status_code, 400)

    def test_backlog_filter_bar_reuses_the_task_form_pickers(self):
        self.project.labels.create(name="Bug", color="#ff0000")
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertContains(response, 'placeholder="Filter by assignee"')
        self.assertContains(response, 'placeholder="Filter by label"')
        self.assertContains(response, "Unassigned")
        # The filter picker must not offer label creation, even to admins.
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        html = response.content.decode()
        filter_bar = html.split('id="task-filters"')[1].split("</select>")[0]
        self.assertIn(
            f"labelSelector('{escapejs('filter-label-selected')}'", filter_bar
        )
        self.assertIn(", '')", filter_bar)

    def test_archived_project_backlog_has_no_bulk_controls(self):
        from django.utils import timezone

        create_task(self.project, self.admin, title="Queued work")
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertNotContains(response, "Send to board")
        self.assertNotContains(response, "toggleSelectAll()")
        self.assertNotContains(response, "data-bulk-toolbar")
        self.assertContains(response, 'id="task-filters"')

    def test_partial_returns_content_wrapper(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertTemplateUsed(response, "projects/ui/partials/_content.html")
        self.assertContains(response, 'id="project-content"')

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertEqual(response.status_code, 404)


class OverviewActivityTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_overview_shows_recent_events(self):
        create_task(self.project, self.admin, title="Paint the shed")
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Recent activity")
        self.assertContains(resp, "Task created")
        self.assertContains(resp, "Paint the shed")

    def test_overview_empty_activity_state(self):
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(resp, "No activity yet.")

    def test_overview_activity_links_to_task(self):
        task = create_task(self.project, self.admin, title="Paint the shed")
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(resp, f"openTask('{escapejs(task.uuid)}')")

    def test_overview_activity_deleted_task_is_not_clickable(self):
        task = create_task(self.project, self.admin, title="Paint the shed")
        task_uuid = task.uuid
        task.delete()
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(resp, "Paint the shed")
        self.assertNotContains(resp, f"openTask('{escapejs(task_uuid)}')")

    def test_overview_activity_deleted_task_still_shows_reference(self):
        task = create_task(self.project, self.admin, title="Paint the shed")
        task_number = task.number
        delete_task(task, actor=self.admin)
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(resp, f"{self.project.key}-{task_number}")

    def test_overview_activity_shows_status_transition(self):
        task = create_task(self.project, self.admin, title="Paint the shed")
        TaskEvent.objects.create(
            project=self.project,
            task=task,
            task_title=task.title,
            actor=self.admin,
            type=TaskEvent.Type.MOVED,
            from_status="Backlog",
            to_status="In progress",
        )
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(resp, "Backlog &rarr; In progress")


class SidebarTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_switcher_lists_only_accessible_projects(self):
        personal = get_or_create_personal_project(self.member)
        other = Project.objects.create(
            name="Admin only", created_by=self.admin, type=Project.Type.KANBAN
        )
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(response, "Website")
        self.assertContains(response, personal.name)
        self.assertNotContains(response, "Admin only")
        sidebar_uuids = [p.uuid for p in response.context["projects"]]
        self.assertNotIn(other.uuid, sidebar_uuids)
        self.assertEqual(sidebar_uuids[0], personal.uuid)

    def test_sidebar_links_to_project_views(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(response, f"/projects/{self.project.uuid}/backlog")
        self.assertContains(response, f"/projects/{self.project.uuid}/board")

    def test_partial_response_has_no_sidebar(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/board", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertNotContains(response, "drawer-side")
        self.assertNotIn("projects", response.context)

    def _sidebar_counts_island(self, response):
        html = response.content.decode()
        start = html.index('<script id="project-sidebar-counts"')
        body = html[html.index(">", start) + 1 : html.index("</script>", start)]
        return json.loads(body)

    def test_every_view_fragment_carries_fresh_sidebar_counts(self):
        # The sidebar sits outside #project-content: after a task leaves the
        # backlog, the swapped fragment is the only way its badges learn it.
        backlog_status = self.project.statuses.get(name="Backlog")
        todo_status = self.project.statuses.get(name="To do")
        done_status = self.project.statuses.get(name="Done")
        create_task(self.project, self.admin, title="Queued", status=backlog_status)
        create_task(self.project, self.admin, title="Active", status=todo_status)
        create_task(self.project, self.admin, title="Shipped", status=done_status)
        self.client.force_login(self.admin)
        base = f"/projects/{self.project.uuid}"
        for path in (
            "",
            "/board",
            "/backlog",
            "/tasks",
            "/timeline",
            "/analytics",
            "/settings",
        ):
            with self.subTest(view=path or "/overview"):
                response = self.client.get(base + path, HTTP_X_ALPINE_REQUEST="1")
                self.assertEqual(
                    self._sidebar_counts_island(response), {"backlog": 1, "open": 2}
                )

    def test_backlog_counts_ignore_the_active_filters(self):
        backlog_status = self.project.statuses.get(name="Backlog")
        create_task(self.project, self.admin, title="Queued", status=backlog_status)
        create_task(self.project, self.admin, title="Parked", status=backlog_status)
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/backlog?q=Queued",
            HTTP_X_ALPINE_REQUEST="1",
        )
        self.assertEqual(self._sidebar_counts_island(response)["backlog"], 2)

    def test_full_page_renders_the_backlog_badge_before_alpine_binds(self):
        backlog_status = self.project.statuses.get(name="Backlog")
        create_task(self.project, self.admin, title="Queued", status=backlog_status)
        create_task(self.project, self.admin, title="Parked", status=backlog_status)
        self.client.force_login(self.admin)
        # Settings used to leave the badge out of the page altogether.
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertRegex(
            response.content.decode(), r'x-text="sidebarCounts\.backlog"\s*>2</span>'
        )


class SettingsViewTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_admin_gets_settings_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/ui/project.html")
        self.assertEqual(response.context["view"], "settings")

    def test_project_data_embeds_done_retention(self):
        self.project.done_retention_days = 14
        self.project.save(update_fields=["done_retention_days"])
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(response.context["project_data"]["done_retention_days"], 14)

    def test_retention_slider_has_one_stop_per_preset_and_always(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        presets = Project.DONE_RETENTION_PRESETS
        self.assertContains(response, 'id="retention-presets-data"')
        self.assertContains(response, f'max="{len(presets)}"')
        for days in presets:
            self.assertContains(response, f"<span>{days}d</span>")

    def test_member_gets_404(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(response.status_code, 404)

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(response.status_code, 404)

    def test_partial_returns_content_wrapper(self):
        self.client.force_login(self.admin)
        response = self.client.get(
            f"/projects/{self.project.uuid}/settings", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertTemplateUsed(response, "projects/ui/partials/_content.html")
        self.assertContains(response, 'id="project-content"')

    def test_columns_data_includes_task_counts(self):
        todo = self.project.statuses.get(name="To do")
        create_task(self.project, self.admin, title="A", status=todo)
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        by_name = {c["name"]: c for c in response.context["columns_data"]}
        self.assertEqual(by_name["To do"]["task_count"], 1)
        self.assertEqual(by_name["Done"]["task_count"], 0)

    def test_sidebar_shows_settings_entry_for_admin_only(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertContains(response, f"/projects/{self.project.uuid}/settings")
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertNotContains(response, f"/projects/{self.project.uuid}/settings")

    def test_archived_project_settings_reachable(self):
        from django.utils import timezone

        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(response.status_code, 200)

    def test_settings_page_has_general_and_danger_sections(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertContains(response, 'id="settings-general"')
        self.assertContains(response, 'id="settings-danger"')
        self.assertContains(response, "writable: true")

    def test_settings_page_offers_both_board_models(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertContains(response, 'id="settings-board-model"')
        self.assertContains(response, "convertTo('kanban')")
        self.assertContains(response, "convertTo('scrum')")
        self.assertContains(response, "current: 'kanban'")

    def test_personal_project_hides_danger_zone_and_group(self):
        personal = get_or_create_personal_project(self.admin)
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{personal.uuid}/settings")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="settings-danger"')
        self.assertNotContains(response, 'id="settings-group"')
        self.assertNotContains(response, 'id="settings-board-model"')

    def test_archived_project_passes_writable_false_to_general(self):
        from django.utils import timezone

        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertContains(response, "writable: false")

    def test_settings_context_exposes_attached_groups(self):
        devs = Group.objects.create(name="devs")
        design = Group.objects.create(name="design")
        self.project.groups.add(devs, design)
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(
            response.context["project_data"]["groups"],
            [
                {"id": design.pk, "name": "design"},
                {"id": devs.pk, "name": "devs"},
            ],
        )

    def test_settings_page_has_columns_section(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertContains(response, 'id="settings-columns"')

    def test_settings_page_has_labels_and_members_sections(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertContains(response, 'id="settings-labels"')
        self.assertContains(response, 'id="settings-members"')
        self.assertContains(response, 'id="settings-group"')

    def test_personal_project_hides_members_section(self):
        personal = get_or_create_personal_project(self.admin)
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{personal.uuid}/settings")
        self.assertContains(response, 'id="settings-labels"')
        self.assertNotContains(response, 'id="settings-members"')


class AllTasksViewTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def _seed_one_task_per_category(self):
        backlog = self.project.statuses.get(name="Backlog")
        todo = self.project.statuses.get(name="To do")
        done = self.project.statuses.get(name="Done")
        create_task(self.project, self.admin, title="Queued work", status=backlog)
        create_task(self.project, self.admin, title="Active work", status=todo)
        create_task(self.project, self.admin, title="Shipped work", status=done)

    def test_renders_tasks_from_all_categories(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "projects/ui/project.html")
        self.assertEqual(response.context["view"], "tasks")
        self.assertEqual(len(response.context["all_tasks"]), 3)
        self.assertContains(response, "Queued work")
        self.assertContains(response, "Active work")
        self.assertContains(response, "Shipped work")

    def test_tasks_follow_status_position_order(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        html = response.content.decode()
        self.assertLess(html.index("Queued work"), html.index("Active work"))
        self.assertLess(html.index("Active work"), html.index("Shipped work"))

    def test_rows_are_selectable_but_not_reorderable(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, "Select task", count=3)
        self.assertContains(response, "toggleSelectAll()")
        self.assertNotContains(response, "Send to board")
        self.assertNotContains(response, 'draggable="true"')

    def test_has_the_selection_toolbar(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, "data-bulk-toolbar")
        for action_id in ("assign", "set_labels", "set_priority", "set_due", "delete"):
            self.assertContains(response, f"bulkCan('{action_id}')")
        self.assertContains(response, "bulkDeleteSelected()")
        self.assertContains(response, 'placeholder="Search members"')

    def test_archived_project_has_no_selection_controls(self):
        from django.utils import timezone

        self._seed_one_task_per_category()
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertNotContains(response, "Select task")
        self.assertNotContains(response, "data-bulk-toolbar")

    def test_wraps_tasks_in_the_filter_swap_target(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, 'id="task-collection"')

    def test_status_filter_applies_server_side(self):
        self._seed_one_task_per_category()
        todo = self.project.statuses.get(name="To do")
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/tasks", {"status": str(todo.uuid)}
        )
        self.assertContains(response, "Active work")
        self.assertNotContains(response, "Queued work")
        self.assertNotContains(response, "Shipped work")

    def test_no_match_shows_filtered_empty_state(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/tasks", {"priority": "urgent"}
        )
        self.assertContains(response, "No tasks match the current filters.")
        self.assertNotContains(response, "This project has no tasks yet.")

    def test_partial_returns_content_wrapper(self):
        self.client.force_login(self.member)
        response = self.client.get(
            f"/projects/{self.project.uuid}/tasks", HTTP_X_ALPINE_REQUEST="1"
        )
        self.assertTemplateUsed(response, "projects/ui/partials/_content.html")
        self.assertTemplateNotUsed(response, "projects/ui/project.html")
        self.assertContains(response, 'id="all-tasks"')

    def test_empty_project_shows_empty_state(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, "This project has no tasks yet.")

    def test_render_cap_truncates_with_a_notice(self):
        self._seed_one_task_per_category()
        self.client.force_login(self.member)
        with patch("workspace.projects.ui.views.TASK_RENDER_LIMIT", 2):
            response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertEqual(len(response.context["all_tasks"]), 2)
        self.assertContains(response, "Only the first 2 tasks are shown")

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertEqual(response.status_code, 404)

    def test_sidebar_links_to_all_tasks(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}")
        self.assertContains(response, f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, "All tasks")

    def test_backlog_rows_keep_bulk_controls(self):
        # Regression: the readonly flags must not leak into the backlog tab.
        backlog = self.project.statuses.get(name="Backlog")
        create_task(self.project, self.admin, title="Queued work", status=backlog)
        self.client.force_login(self.admin)
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertContains(response, "Select task")
        self.assertContains(response, 'draggable="true"')

    def test_status_filter_renders_only_on_all_tasks_view(self):
        # "All statuses" is the filter-only row of the status selector: the
        # modal and panel variants render without it, so it marks the filter.
        self.client.force_login(self.member)
        response = self.client.get(f"/projects/{self.project.uuid}/tasks")
        self.assertContains(response, "All statuses")
        self.assertContains(response, "filters.status = status.uuid")
        response = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertNotContains(response, "All statuses")
        response = self.client.get(f"/projects/{self.project.uuid}/board")
        self.assertNotContains(response, "All statuses")


class BoardLabelSelectorTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    """Task modal label combobox: admins get inline create, members only pick."""

    def board(self):
        return self.client.get(f"/projects/{self.project.uuid}/board")

    def test_admin_gets_the_create_endpoint(self):
        self.client.force_login(self.admin)
        resp = self.board()
        self.assertContains(resp, "labelSelector(")
        self.assertContains(
            resp, escapejs(f"/api/v1/projects/{self.project.uuid}/labels")
        )

    def test_member_gets_the_selector_without_the_create_endpoint(self):
        self.client.force_login(self.member)
        resp = self.board()
        self.assertContains(resp, "labelSelector(")
        self.assertNotContains(
            resp, escapejs(f"/api/v1/projects/{self.project.uuid}/labels")
        )

    def test_member_modal_section_collapses_without_labels(self):
        # Members cannot create labels, so an empty project hides the section
        # client-side; admins always see it (they can create the first label).
        self.client.force_login(self.member)
        self.assertContains(self.board(), 'x-show="labels.length"')
        self.client.force_login(self.admin)
        self.assertNotContains(self.board(), 'x-show="labels.length"')


class BoardEstimateTotalsTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.project.estimate_unit = "points"
        self.project.save(update_fields=["estimate_unit"])
        self.board_url = f"/projects/{self.project.uuid}/board"

    def _todo_column(self, resp):
        return next(c for c in resp.context["columns"] if c["status"] == self.todo)

    def test_column_total_sums_the_estimates(self):
        create_task(
            self.project,
            self.admin,
            title="a",
            status=self.todo,
            estimate=Decimal("2"),
        )
        create_task(
            self.project,
            self.admin,
            title="b",
            status=self.todo,
            estimate=Decimal("3.5"),
        )
        create_task(self.project, self.admin, title="c", status=self.todo)
        self.client.force_login(self.member)
        resp = self.client.get(self.board_url)
        self.assertEqual(self._todo_column(resp)["estimate_total"], Decimal("5.5"))

    def test_total_follows_the_active_filters(self):
        create_task(
            self.project,
            self.admin,
            title="a",
            status=self.todo,
            estimate=Decimal("2"),
            priority="high",
        )
        create_task(
            self.project,
            self.admin,
            title="b",
            status=self.todo,
            estimate=Decimal("3"),
        )
        self.client.force_login(self.member)
        resp = self.client.get(self.board_url, {"priority": "high"})
        self.assertEqual(self._todo_column(resp)["estimate_total"], Decimal("2"))

    def test_label_filter_does_not_double_count(self):
        # Repeated label filters join the same task once per matching label;
        # the total must not sum the duplicated rows.
        bug = self.project.labels.create(name="bug")
        ui = self.project.labels.create(name="ui")
        task = create_task(
            self.project,
            self.admin,
            title="a",
            status=self.todo,
            estimate=Decimal("3"),
        )
        task.labels.set([bug, ui])
        self.client.force_login(self.member)
        resp = self.client.get(self.board_url, {"label": [str(bug.uuid), str(ui.uuid)]})
        self.assertEqual(self._todo_column(resp)["estimate_total"], Decimal("3"))

    def test_totals_zero_when_estimation_is_disabled(self):
        self.project.estimate_unit = ""
        self.project.save(update_fields=["estimate_unit"])
        create_task(
            self.project,
            self.admin,
            title="a",
            status=self.todo,
            estimate=Decimal("2"),
        )
        self.client.force_login(self.member)
        resp = self.client.get(self.board_url)
        self.assertEqual(self._todo_column(resp)["estimate_total"], 0)


class BacklogEstimateTotalTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def test_backlog_total_sums_the_estimates(self):
        self.project.estimate_unit = "hours"
        self.project.save(update_fields=["estimate_unit"])
        create_task(self.project, self.admin, title="a", estimate=Decimal("1.5"))
        create_task(self.project, self.admin, title="b", estimate=Decimal("2"))
        create_task(self.project, self.admin, title="c")
        self.client.force_login(self.member)
        resp = self.client.get(f"/projects/{self.project.uuid}/backlog")
        self.assertEqual(resp.context["estimate_total"], Decimal("3.5"))


class SettingsEstimateUnitContextTests(
    SettingsCleanupMixin, ProjectTestMixin, TestCase
):
    def test_project_data_carries_the_unit(self):
        self.project.estimate_unit = "points"
        self.project.save(update_fields=["estimate_unit"])
        self.client.force_login(self.admin)
        resp = self.client.get(f"/projects/{self.project.uuid}/settings")
        self.assertEqual(resp.context["project_data"]["estimate_unit"], "points")


class BoardBlockedBadgeTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        todo = self.project.statuses.get(name="To do")
        self.blocker = create_task(
            self.project, self.admin, title="Blocker", status=todo
        )
        self.blocked = create_task(
            self.project, self.admin, title="Blocked one", status=todo
        )
        create_link(self.blocker, self.blocked, "blocks")

    def _board(self):
        self.client.force_login(self.member)
        return self.client.get(f"/projects/{self.project.uuid}/board")

    def test_card_carries_the_badge_when_blocked_by_an_open_task(self):
        response = self._board()
        self.assertContains(response, "data-blocked-badge", count=1)
        tasks = {t.title: t for c in response.context["columns"] for t in c["tasks"]}
        self.assertTrue(tasks["Blocked one"].is_blocked)
        self.assertFalse(tasks["Blocker"].is_blocked)

    def test_done_blocker_clears_the_badge(self):
        done = self.project.statuses.get(name="Done")
        self.blocker.status = done
        self.blocker.save(update_fields=["status"])
        response = self._board()
        self.assertNotContains(response, "data-blocked-badge")

    def test_blocker_in_a_project_the_viewer_cannot_access_shows_no_badge(self):
        secret = create_project(self.admin, name="Secret")
        hidden_blocker = create_task(secret, self.admin, title="Hidden")
        create_link(hidden_blocker, self.blocker, "blocks")
        response = self._board()
        tasks = {t.title: t for c in response.context["columns"] for t in c["tasks"]}
        self.assertFalse(tasks["Blocker"].is_blocked)
        self.assertContains(response, "data-blocked-badge", count=1)


class CompleteControlTests(SettingsCleanupMixin, ProjectTestMixin, TestCase):
    """The done control of rows and cards, apart from the selection box."""

    def setUp(self):
        super().setUp()
        self.todo = self.project.statuses.get(name="To do")
        self.backlog = self.project.statuses.get(name="Backlog")
        self.done = self.project.statuses.get(name="Done")

    def _get(self, view):
        self.client.force_login(self.member)
        return self.client.get(f"/projects/{self.project.uuid}/{view}")

    def test_board_cards_offer_it(self):
        create_task(self.project, self.admin, title="Open card", status=self.todo)
        self.assertContains(self._get("board"), "data-complete-task", count=1)

    def test_backlog_rows_offer_it(self):
        create_task(self.project, self.admin, title="Open row", status=self.backlog)
        self.assertContains(self._get("backlog"), "data-complete-task", count=1)

    def test_task_list_rows_offer_it_and_mark_done_ones(self):
        create_task(self.project, self.admin, title="Open row", status=self.todo)
        create_task(self.project, self.admin, title="Closed row", status=self.done)
        response = self._get("tasks")
        self.assertContains(response, "data-complete-task", count=1)
        self.assertContains(response, "data-task-done", count=1)

    def test_absent_where_the_task_cannot_be_moved(self):
        create_task(self.project, self.admin, title="Open card", status=self.todo)
        self.project.archived_at = timezone.now()
        self.project.save(update_fields=["archived_at"])
        for view in ("board", "backlog", "tasks"):
            with self.subTest(view=view):
                response = self._get(view)
                self.assertNotContains(response, "data-complete-task")
                self.assertNotContains(response, "data-task-done")
