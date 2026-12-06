"""E2E: a task completed from the Today card leaves it, and the card keeps
the filter it was on.

The row asks the card to reload through a window event, and the fresh card
resumes what the one it replaces was showing: two scripts of two modules and
a swap, which only a browser runs together.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from playwright.sync_api import expect

from workspace.calendar.models import Calendar, Event, EventMember
from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.projects.models import Task, TaskStatus
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task


class TodayCompletionTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        project = create_project(self.user, name="Website")
        self.todo = project.statuses.get(name="To do")

        def urgent_task(title):
            # Listed whatever the day, so the test holds at midnight.
            return create_task(
                project,
                self.user,
                title=title,
                status=self.todo,
                priority=Task.Priority.URGENT,
                assignees=[self.user],
            )

        self.task = urgent_task("Call the plumber")
        urgent_task("Pay the invoice")
        # A second source: the card only has filters with two of them.
        organizer = self.create_user(username="bob")
        start = timezone.now() + timedelta(days=3)
        kickoff = Event.objects.create(
            calendar=Calendar.objects.create(name="Team", owner=organizer),
            owner=organizer,
            title="Kickoff",
            start=start,
            end=start + timedelta(hours=1),
        )
        EventMember.objects.create(
            event=kickoff, user=self.user, status=EventMember.Status.PENDING
        )
        self.login_as(self.user)
        self.page.goto(f"{self.live_server_url}/")
        # The debug toolbar overlays the page and swallows pointer events.
        self.page.add_style_tag(content="#djDebugRoot { display: none !important; }")
        self.card = self.page.locator("#dashboard-today")
        expect(self.card.get_by_text("Kickoff")).to_be_visible()

    def test_a_completed_task_leaves_the_card_which_keeps_its_filter(self):
        self.card.locator('[data-today-filter="tasks"]').click()
        expect(self.card.get_by_text("Kickoff")).to_be_hidden()

        row = self.card.locator("li", has_text="Call the plumber")
        row.locator("[data-complete-task]").click()

        expect(self.card.get_by_text("Call the plumber")).to_have_count(0)
        expect(self.card.get_by_text("Pay the invoice")).to_be_visible()
        expect(self.card.get_by_text("Kickoff")).to_be_hidden()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status.category, TaskStatus.Category.DONE)

        self.page.get_by_role("button", name="Undo").click()

        expect(self.card.get_by_text("Call the plumber")).to_be_visible()
        expect(self.card.get_by_text("Kickoff")).to_be_hidden()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)
