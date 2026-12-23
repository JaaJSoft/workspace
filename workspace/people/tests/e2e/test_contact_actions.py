"""Reach a contact from their card or their menu: every link lands prefilled."""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.mail.models import MailAccount
from workspace.people.services.persons import create_person


class ContactActionsTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        MailAccount.objects.create(
            owner=self.user,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice",
        )
        self.person = create_person(
            owner=self.user,
            display_name="Bob Martin",
            emails=[
                {"value": "bob@example.com", "type": "work"},
                {"value": "bob@home.org", "type": "home"},
            ],
            phones=[{"value": "06 12 34 56 78", "type": "cell"}],
        )
        self.login_as(self.user)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.goto(f"{self.live_server_url}/people?person={self.person.uuid}")
        self.buttons = self.page.get_by_test_id("contact-actions")
        self.menu = self.page.locator("#people-context-menu")

    def test_an_address_picked_on_the_card_opens_the_composer_on_it(self):
        self.buttons.get_by_role("button", name="Write an email").click()
        expect(self.menu).to_be_visible()
        self.menu.get_by_role("link", name="bob@home.org").click()
        compose = self.page.locator("#mail-compose-dialog")
        expect(compose).to_be_visible()
        expect(compose).to_contain_text("bob@home.org")

    def test_the_context_menu_lists_the_addresses_then_follows_one(self):
        self.page.locator("#person-list a", has_text="Bob Martin").click(button="right")
        expect(self.menu.get_by_role("link", name="Call")).to_have_attribute(
            "href", "tel:0612345678"
        )
        self.menu.get_by_role("button", name="Write an email").click()
        expect(self.menu.get_by_role("link", name="bob@example.com")).to_be_visible()
        expect(self.menu.get_by_role("button", name="Delete")).to_have_count(0)
        self.menu.get_by_role("link", name="bob@example.com").click()
        expect(self.page.locator("#mail-compose-dialog")).to_contain_text(
            "bob@example.com"
        )

    def test_inviting_opens_the_event_form_with_the_contact_as_a_guest(self):
        self.buttons.get_by_role("link", name="Invite to an event").click()
        expect(self.page.get_by_test_id("invitee-chips")).to_contain_text("Bob Martin")

    def test_a_link_follows_the_value_once_saved(self):
        panel = self.page.locator("#person-panel")
        links = panel.locator('a[href^="tel:"]')
        # The button of the card, and the link next to the number.
        expect(links).to_have_count(2)
        number = panel.locator('input[x-model="entry.value"]').nth(2)
        number.fill("07 00 00 00 00")
        expect(links).to_have_count(0)
        expect(self.buttons).to_contain_text("Call")
        number.press("Tab")
        expect(links).to_have_count(2)
        expect(links.nth(0)).to_have_attribute("href", "tel:0700000000")
        expect(links.nth(1)).to_have_attribute("href", "tel:0700000000")

    def test_a_refresh_that_fails_leaves_no_link_to_the_old_value(self):
        panel = self.page.locator("#person-panel")
        links = panel.locator('a[href^="tel:"]')
        expect(links).to_have_count(2)
        self.page.route("**/people/available-actions", lambda route: route.abort())
        number = panel.locator('input[x-model="entry.value"]').nth(2)
        number.fill("07 00 00 00 00")
        with self.page.expect_request_finished(
            lambda request: request.method == "PATCH"
        ):
            number.press("Tab")
        expect(links).to_have_count(0)
