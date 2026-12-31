"""E2E: what the share dialog shows of a file it cannot tell everything about.

The JS tests hold the component's state and which requests leave. What only a
browser shows is that the template follows it: no public links for who does
not manage them, an error rather than an empty list, and a dialog left while
it saves whose changes still land on their own file.
"""

from __future__ import annotations

from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.files.models import FileShare
from workspace.files.services import tree


class ShareModalTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.create_user(username="alice")
        self.bob = self.create_user(username="bob")
        self.carol = self.create_user(username="carol")
        self.dave = self.create_user(username="dave")
        team = Group.objects.create(name="Team")
        for user in (self.alice, self.bob):
            user.groups.add(team)
        root = tree.create_folder(self.alice, "Team", group=team)
        self.plan = tree.create_file(
            self.alice, "plan.txt", parent=root, content=ContentFile(b"plan")
        )
        self.notes = tree.create_file(
            self.alice, "notes.txt", content=ContentFile(b"notes")
        )
        FileShare.objects.create(
            file=self.plan, shared_by=self.alice, shared_with=self.carol
        )

    def _open(self, file_obj):
        self.page.evaluate(
            """([uuid, name]) => window.dispatchEvent(new CustomEvent(
                'open-share-modal', { detail: { uuid, name, nodeType: 'file' } }
            ))""",
            [str(file_obj.uuid), file_obj.name],
        )
        return self.page.locator("dialog[open]")

    def _open_as(self, user, file_obj):
        self.login_as(user)
        self.page.goto(f"{self.live_server_url}/files")
        return self._open(file_obj)

    def test_a_group_member_shares_the_file_but_is_offered_no_public_link(self):
        dialog = self._open_as(self.bob, self.plan)

        expect(dialog.get_by_text("carol", exact=True)).to_be_visible()
        expect(dialog.locator("[data-share-links]")).to_be_hidden()
        expect(dialog.get_by_role("button", name="Create link")).to_be_hidden()

    def test_the_owner_is_offered_the_public_links(self):
        dialog = self._open_as(self.alice, self.plan)

        expect(dialog.get_by_text("No public links")).to_be_visible()
        expect(dialog.get_by_role("button", name="Create link")).to_be_visible()

    def test_lists_that_failed_to_load_are_not_shown_as_empty(self):
        self.page.route("**/api/v1/files/*/shares", lambda route: route.abort())
        self.page.route(
            "**/api/v1/files/*/share-links", lambda route: route.fulfill(status=500)
        )
        dialog = self._open_as(self.alice, self.plan)

        expect(
            dialog.get_by_text("The list of shares could not be loaded.")
        ).to_be_visible()
        expect(
            dialog.get_by_text("The public links could not be loaded.")
        ).to_be_visible()
        expect(dialog.get_by_text("Not shared with anyone yet")).to_be_hidden()
        expect(dialog.get_by_text("No public links")).to_be_hidden()

    def test_a_dialog_left_while_it_saves_shares_its_own_file(self):
        dialog = self._open_as(self.alice, self.plan)
        search = dialog.get_by_placeholder("Search by username or name...")
        for name in ("bob", "dave"):
            search.fill(name)
            dialog.get_by_text(name, exact=True).first.click()
        expect(dialog.get_by_text("New", exact=True)).to_have_count(2)
        waiting = []

        def hold_first(route):
            if route.request.method == "POST" and not waiting:
                waiting.append(route)
            else:
                route.continue_()

        self.page.route("**/api/v1/files/*/shares", hold_first)
        with self.page.expect_request(
            lambda request: request.method == "POST" and "/shares" in request.url
        ):
            dialog.get_by_role("button", name="Save").click()
        # A change made now would not be part of the save that is leaving.
        expect(search).to_be_disabled()
        expect(dialog.get_by_role("combobox").first).to_be_disabled()
        self.page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        self._open(self.notes)
        expect(dialog.get_by_text("Not shared with anyone yet")).to_be_visible()

        waiting[0].continue_()

        expect(self.page.get_by_text("Sharing updated")).to_be_attached()
        expect(dialog.get_by_text("notes.txt")).to_be_visible()
        self.assertEqual(
            set(self.plan.shares.values_list("shared_with__username", flat=True)),
            {"bob", "carol", "dave"},
        )
        self.assertFalse(self.notes.shares.exists())
