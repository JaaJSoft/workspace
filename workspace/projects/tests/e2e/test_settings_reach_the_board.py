"""E2E: what the project settings change shows on the board without a reload.

The settings, the board and the backlog are swapped in one after the other,
while the new-task dialog and the task panel stay on the page: what they list
has to follow what was changed in between.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from datetime import date

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task


class SettingsReachTheBoardTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        self.other = self.create_user(username="bob")
        self.project = create_project(self.user, name="Website")
        self.task = create_task(self.project, self.user, title="Write the brief")
        self.base = f"{self.live_server_url}/projects/{self.project.uuid}"
        self.login_as(self.user)

    def _open(self, path):
        self.page.goto(f"{self.base}{path}")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _go_to_board(self):
        self.page.locator(r'a[x-target\.push][href$="/board"]').first.click()
        expect(self.page.locator("[data-column-list]").first).to_be_visible()

    def test_a_column_changed_in_the_settings_is_offered_to_a_new_task(self):
        self._open("/settings")
        self.page.get_by_role("button", name="Add column").click()
        columns = self.page.locator("[x-data^=projectColumns]")
        columns.locator("input[x-model='addForm.name']").fill("Review")
        columns.get_by_role("button", name="Add", exact=True).click()
        expect(columns.get_by_role("button", name="Review", exact=True)).to_be_visible()
        columns.get_by_role("button", name="To do", exact=True).click()
        columns.locator("input[x-model='editName']").fill("Next")
        columns.locator("input[x-model='editName']").press("Enter")
        expect(columns.get_by_role("button", name="Next", exact=True)).to_be_visible()

        self._go_to_board()
        review = self.project.statuses.get(name="Review")
        self.page.locator(f"[data-status-uuid='{review.uuid}']").get_by_title(
            "New task"
        ).click()

        dialog = self.page.locator("dialog[open]")
        status = dialog.get_by_role("button", name="Status Review")
        expect(status).to_be_visible()
        status.click()
        expect(dialog.get_by_role("menuitemradio", name="Review")).to_be_visible()
        expect(dialog.get_by_role("menuitemradio", name="Next")).to_be_visible()
        expect(dialog.get_by_role("menuitemradio", name="To do")).to_have_count(0)

    def test_a_member_added_in_the_settings_is_offered_by_the_panel(self):
        self._open(f"/settings?task={self.task.uuid}")
        members = self.page.locator("#settings-members")
        members.get_by_placeholder("Add a member by username or name").fill("bob")
        members.get_by_role("button", name="bob").first.click()
        expect(members.get_by_role("button", name="Remove member")).to_have_count(2)

        self._go_to_board()
        panel = self.page.locator("#task-panel")
        panel.get_by_role("button", name="Assignees").click()
        panel.get_by_placeholder("Add assignee...").click()
        panel.get_by_role("button", name="bob").click()

        expect(panel.get_by_role("button", name="Remove bob")).to_be_visible()
        self.assertEqual(list(self.task.assignees.all()), [self.other])

    def test_an_open_rename_survives_the_save_of_the_previous_one(self):
        # The save re-sorts the epics, which moves the row being typed in.
        for name in ("Alpha", "Beta", "Gamma"):
            self.project.epics.create(name=name)
        self._open("/settings")
        epics = self.page.locator("#settings-epics")
        editor = epics.locator("input[x-model='editName']")
        held = []
        self.page.route("**/api/v1/projects/epics/*", held.append)

        epics.get_by_role("button", name="Alpha", exact=True).click()
        editor.fill("Zulu")
        epics.get_by_role("button", name="Beta", exact=True).click()
        expect(editor).to_have_value("Beta")
        editor.fill("Beta, half-ty")
        self.assertEqual(len(held), 1)
        held[0].continue_()

        expect(epics.get_by_role("button", name="Zulu", exact=True)).to_be_visible()
        expect(editor).to_have_value("Beta, half-ty")
        expect(editor).to_be_focused()
        self.assertEqual(len(held), 1)

    def test_an_archived_project_still_shows_the_target_date_of_an_epic(self):
        self.project.epics.create(name="Launch", target_date=date(2026, 10, 3))
        self.project.archived_at = self.project.created_at
        self.project.save(update_fields=["archived_at"])
        self._open("/settings")
        expect(self.page.locator("#settings-epics")).to_contain_text("Oct 3")

    def test_a_card_dropped_offline_goes_back_with_a_message(self):
        todo = self.project.statuses.get(name="To do")
        progress = self.project.statuses.get(name="In progress")
        task = create_task(self.project, self.user, title="Movable", status=todo)
        self._open("/board")
        card = f"[data-task-uuid='{task.uuid}']"
        column = "[data-status-uuid='{}']"
        self.context.set_offline(True)
        self.page.drag_and_drop(card, column.format(progress.uuid))
        expect(self.page.get_by_text("Could not save the new order.")).to_be_visible()
        expect(
            self.page.locator(column.format(todo.uuid)).locator(card)
        ).to_be_visible()
        expect(self.page.get_by_test_id("task-collection-loading")).to_be_hidden()
        self.context.set_offline(False)
