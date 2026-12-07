"""E2E: a closed dropdown takes no click.

The stylesheet hides the panel of a closed dropdown with ``display: none``,
which a display utility on the same element (``flex``) overrides: the panel
stays laid out, transparent, over whatever sits below its button, and takes
the clicks meant for it. The markup reads right and so does a screenshot, so
only the geometry a browser computes can tell.
"""

from __future__ import annotations

import re

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.projects.models import Project, TaskStatus
from workspace.projects.services.epics import create_epic
from workspace.projects.services.labels import create_label
from workspace.projects.services.projects import create_project
from workspace.projects.services.sprints import create_sprint, start_sprint
from workspace.projects.services.tasks import create_task

# The panels laid out although nothing opened their dropdown.
LAID_OUT_WHILE_CLOSED = """() =>
    Array.from(document.querySelectorAll('.dropdown-content'))
        .filter((panel) => {
            const dropdown = panel.closest('.dropdown');
            return !dropdown.matches(':focus-within, .dropdown-open, [open]');
        })
        .filter((panel) => panel.getClientRects().length > 0)
        .map((panel) => panel.textContent.replace(/\\s+/g, ' ').trim().slice(0, 40))
"""


class ClosedDropdownTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.project = create_project(
            self.user, name="Website", project_type=Project.Type.SCRUM
        )
        self.backlog = self.project.statuses.get(category=TaskStatus.Category.BACKLOG)
        self.todo = (
            self.project.statuses.filter(category=TaskStatus.Category.ACTIVE)
            .order_by("position")
            .first()
        )
        self.sprint = create_sprint(self.project, actor=self.user, name="Sprint 1")
        self.later = create_sprint(self.project, actor=self.user, name="Sprint 2")
        start_sprint(self.sprint, actor=self.user)
        self.first = create_task(
            self.project, self.user, title="Write the brief", status=self.backlog
        )
        create_task(
            self.project,
            self.user,
            title="Plan the launch",
            status=self.todo,
            sprint=self.sprint,
        )
        self.login_as(self.user)

    def _open(self, view, ready="#project-content [data-task-uuid]"):
        self.page.goto(f"{self.live_server_url}/projects/{self.project.uuid}/{view}")
        # The debug toolbar overlays the pane and swallows pointer events.
        self.page.add_style_tag(content="#djDebugRoot { display: none !important; }")
        expect(self.page.locator(ready).first).to_be_visible()

    def _laid_out_while_closed(self):
        return self.page.evaluate(LAID_OUT_WHILE_CLOSED)

    def test_the_sprint_switcher_leaves_the_board_search_to_its_clicks(self):
        self._open("board")
        self.assertEqual(self._laid_out_while_closed(), [])

        search = self.page.get_by_placeholder("Search tasks")
        search.click()

        expect(search).to_be_focused()

    def test_the_sprint_switcher_leaves_the_first_backlog_row_to_its_clicks(self):
        self._open("backlog")
        self.assertEqual(self._laid_out_while_closed(), [])

        row = self.page.locator("#project-content [data-task-uuid]").first
        row.locator("[data-complete-task]").click()

        expect(self.page.locator("#app-alerts-container inline-alert")).to_be_visible()
        self.first.refresh_from_db()
        self.assertEqual(self.first.status.category, TaskStatus.Category.DONE)

    def test_the_sprint_switcher_still_opens_on_its_entries(self):
        self._open("backlog")

        self.page.get_by_role("button", name="Whole backlog").click()
        self.page.get_by_role("link", name="Sprint 2").click()

        expect(self.page).to_have_url(re.compile(rf"\?sprint={self.later.uuid}$"))

    def test_the_color_pickers_of_the_settings_leave_the_rows_below_alone(self):
        create_epic(self.project, actor=self.user, name="Launch")
        create_label(self.project, actor=self.user, name="bug")
        self._open("settings", ready='[aria-label="Column color"]')
        for picker in ("Column color", "Epic color", "Label color"):
            expect(self.page.get_by_label(picker).first).to_be_visible()

        self.assertEqual(self._laid_out_while_closed(), [])

    def test_a_color_picker_still_opens_on_its_swatches(self):
        self._open("settings", ready='[aria-label="Column color"]')
        column = self.project.statuses.order_by("position", "created_at").first()

        picker = self.page.get_by_label("Column color").first
        picker.click()
        cyan = picker.locator("xpath=..").get_by_label("Color #06b6d4")
        expect(cyan).to_be_visible()
        with self.page.expect_response(
            lambda response: (
                "/api/v1/projects/statuses/" in response.url
                and response.request.method == "PATCH"
            )
        ):
            cyan.click()

        column.refresh_from_db()
        self.assertEqual(column.color, "#06b6d4")
