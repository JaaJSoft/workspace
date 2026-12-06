"""E2E: the done control of a card, through the board's own script and the
real task API, down to the stored row.

The unit tests answer the control's request with fakes and never bind its
markup, so they hold neither what the server makes of a click nor what the
button does once the answer is in.
"""

from __future__ import annotations

import re

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.projects.models import Task
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import change_task_status, create_task

BOARD = "Alpine.$data(document.querySelector('[x-data*=\"projectBoard\"]'))"


class TaskCompletionTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.project = create_project(self.user, name="Website")
        self.todo = self.project.statuses.get(name="To do")
        self.done = self.project.statuses.get(name="Done")
        self.task = create_task(
            self.project, self.user, title="Write the brief", status=self.todo
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/projects/{self.project.uuid}/board")
        # The debug toolbar overlays the pane and swallows pointer events.
        self.page.add_style_tag(content="#djDebugRoot { display: none !important; }")
        expect(self._control()).to_be_visible()

    def _control(self):
        return self.page.locator("#project-content [data-complete-task]")

    def _toast(self):
        return self.page.locator("#app-alerts-container inline-alert")

    def test_a_click_completes_the_task_and_undo_puts_it_back(self):
        self._control().click()

        expect(self._toast()).to_contain_text('"Write the brief" is done.')
        expect(self.page.locator("#project-content [data-task-done]")).to_be_visible()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.done)
        # The click is the control's alone: the card under it opens nothing.
        self.assertIsNone(self.page.evaluate(f"() => {BOARD}.panelTaskUuid"))

        self._toast().get_by_role("button", name="Undo").click()

        expect(self._control()).to_be_visible()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)
        self.assertIsNone(self.task.completed_at)

    def test_a_task_done_from_another_page_is_said_so_with_nothing_to_undo(self):
        # The stream is stubbed, so the card on screen does not follow.
        change_task_status(Task.objects.get(pk=self.task.pk), self.done)

        self._control().click()

        expect(self._toast()).to_contain_text("This task was already done.")
        expect(self._toast().get_by_role("button", name="Undo")).to_have_count(0)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.done)

    def test_the_control_stays_disabled_once_the_task_is_done(self):
        # The board never gets to draw the card again.
        self.page.route(
            re.compile(r"/projects/[0-9a-f-]+/board"), lambda route: route.abort()
        )

        self._control().click()

        expect(self._toast()).to_contain_text('"Write the brief" is done.')
        expect(self._control()).to_be_disabled()

    def test_the_control_comes_back_after_a_refusal(self):
        self.page.route(
            re.compile(r"/api/v1/projects/tasks/[0-9a-f-]+/complete"),
            lambda route: route.abort(),
        )
        self.page.route(
            re.compile(r"/projects/[0-9a-f-]+/board"), lambda route: route.abort()
        )

        self._control().click()

        expect(self._toast()).to_contain_text("Could not complete the task.")
        expect(self._control()).to_be_enabled()
