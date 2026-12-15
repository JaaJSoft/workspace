"""On a phone the People sidebar is an off-canvas drawer, and it must open.

Below ``lg`` the sidebar holds everything but the list itself: the lists, the
groups, "New contact", Import and Export. The page had no button to reveal it,
so none of that was reachable on a phone. A bar under the list now opens it,
with "New contact" and Import beside it. Choosing a list from the drawer has
to close it too, or the filtered list stays hidden behind it.

Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.people.services.lists import add_members, create_list
from workspace.people.services.persons import create_person

MOBILE_VIEWPORT = {"width": 375, "height": 667}


class PeopleMobileDrawerTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        family = create_list(owner=self.user, name="Family")
        bob = create_person(owner=self.user, display_name="Bob Martin")
        create_person(owner=self.user, display_name="Carol Smith")
        add_members(family, [bob])
        self.login_as(self.user)
        self.page.set_viewport_size(MOBILE_VIEWPORT)
        self.page.goto(f"{self.live_server_url}/people")
        self.sidebar = self.page.locator(".drawer-side aside")
        self.bar = self.page.locator("nav[aria-label='People actions']")

    def test_the_menu_button_opens_the_drawer(self):
        expect(self.sidebar).not_to_be_in_viewport()

        self.bar.get_by_role("button", name="Lists").click()

        expect(self.sidebar).to_be_in_viewport()
        expect(
            self.sidebar.get_by_role("button", name="New contact").first
        ).to_be_visible()

    def test_choosing_a_list_closes_the_drawer_on_the_filtered_list(self):
        self.bar.get_by_role("button", name="Lists").click()
        self.sidebar.get_by_text("Family").click()

        expect(self.sidebar).not_to_be_in_viewport()
        person_list = self.page.locator("#person-list")
        expect(person_list).to_contain_text("Bob Martin")
        expect(person_list).not_to_contain_text("Carol Smith")

    def test_new_contact_is_one_tap_away(self):
        self.bar.get_by_role("button", name="New contact").click()

        expect(self.page.locator("#people-person-dialog")).to_be_visible()
