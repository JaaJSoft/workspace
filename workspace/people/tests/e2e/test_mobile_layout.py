"""On a phone, everything the People sidebar holds stays within reach.

Below ``lg`` the sidebar is an off-canvas drawer and the page had nothing to
open it, so the address books, the lists, "New contact", Import and Export
were out of reach. The address books and lists are now chips over the contact
list, the selected list's actions ride on its chip, and a bar under the list
holds Import, "New contact" and a "More" sheet (Export, New list, Help).

Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.people.services.lists import add_members, create_list
from workspace.people.services.persons import create_person

MOBILE_VIEWPORT = {"width": 375, "height": 667}
DESKTOP_VIEWPORT = {"width": 1280, "height": 900}


class PeopleMobileLayoutTests(PlaywrightTestCase):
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
        self.chips = self.page.get_by_role("group", name="Contacts to show")
        self.bar = self.page.locator("nav[aria-label='People actions']")
        self.sheet = self.page.locator("#people-more-sheet")
        self.person_list = self.page.locator("#person-list")

    def test_a_list_chip_filters_the_contacts(self):
        expect(self.person_list).to_contain_text("Carol Smith")

        self.chips.get_by_role("button", name="Family").click()

        expect(self.person_list).to_contain_text("Bob Martin")
        expect(self.person_list).not_to_contain_text("Carol Smith")

        self.chips.get_by_role("button", name="All").click()
        expect(self.person_list).to_contain_text("Carol Smith")

    def test_the_selected_list_chip_offers_the_list_actions(self):
        actions = self.chips.get_by_role("button", name="Actions for Family")
        expect(actions).to_be_hidden()

        self.chips.get_by_role("button", name="Family").click()
        actions.click()

        menu = self.page.locator("#people-context-menu")
        expect(menu).to_be_visible()
        expect(menu).to_contain_text("Rename")

    def test_new_contact_is_one_tap_away(self):
        self.bar.get_by_role("button", name="New contact").click()

        expect(self.page.locator("#people-person-dialog")).to_be_visible()

    def test_the_more_sheet_leads_to_export_and_new_list(self):
        self.bar.get_by_role("button", name="More").click()
        expect(self.sheet).to_have_attribute("open", "")
        self.sheet.get_by_role("button", name="Export").click()

        expect(self.sheet).not_to_have_attribute("open", "")
        expect(self.page.locator("#people-export-dialog")).to_be_visible()

        self.page.keyboard.press("Escape")
        self.bar.get_by_role("button", name="More").click()
        self.sheet.get_by_role("button", name="New list").click()

        expect(self.page.locator("#people-list-dialog")).to_be_visible()

    def test_widening_past_the_phone_layout_closes_the_more_sheet(self):
        self.bar.get_by_role("button", name="More").click()
        expect(self.sheet).to_have_attribute("open", "")

        self.page.set_viewport_size(DESKTOP_VIEWPORT)

        expect(self.sheet).not_to_have_attribute("open", "")
