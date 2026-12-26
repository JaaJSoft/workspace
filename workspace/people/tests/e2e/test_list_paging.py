"""The contact list loads a page at a time, the rest as it scrolls.

The view tests pin what each page holds; only a browser can prove that the
sentinel asks for the next one and that it lands under the rows shown.
Skipped unless ``E2E=1`` is set.
"""

from __future__ import annotations

from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase
from workspace.people.services.persons import create_person
from workspace.people.services.sync_log import batched_changes
from workspace.people.ui.views import PAGE_SIZE

ROWS = "#person-list a[data-person-uuid]"
NAMES = f"""() => Array.from(
  document.querySelectorAll('{ROWS} .font-medium'), (el) => el.textContent
)"""
HEADERS = """() => Array.from(
  document.querySelectorAll('#person-list [data-section]'), (el) => el.dataset.section
)"""


class PeopleListPagingTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        # Two and a half pages, the first boundary in the middle of a letter.
        half = PAGE_SIZE // 2
        self.names = [
            f"{letter}{i:03}"
            for letter, count in (("A", half), ("B", PAGE_SIZE), ("C", PAGE_SIZE))
            for i in range(count)
        ]
        with batched_changes():
            for name in self.names:
                create_person(owner=self.user, display_name=name)
        self.login_as(self.user)

    def _open(self):
        self.page.goto(f"{self.live_server_url}/people")
        self.page.evaluate("document.getElementById('djDebugRoot')?.remove()")

    def _scroll_until(self, count):
        self.page.wait_for_function(
            f"""() => {{
              if (document.querySelectorAll('{ROWS}').length >= {count}) return true;
              const el = document.getElementById('person-list');
              el.scrollTop = el.scrollHeight;
              return false;
            }}"""
        )

    def test_scrolling_reaches_every_contact_under_one_header_per_letter(self):
        self._open()
        expect(self.page.locator(ROWS)).to_have_count(PAGE_SIZE)

        self._scroll_until(len(self.names))

        self.assertEqual(self.page.evaluate(NAMES), self.names)
        self.assertEqual(self.page.evaluate(HEADERS), ["A", "B", "C"])
        expect(self.page.get_by_role("button", name="Load more")).to_have_count(0)

    def test_contacts_added_elsewhere_land_under_their_own_letter(self):
        self._open()
        expect(self.page.locator(ROWS)).to_have_count(PAGE_SIZE)
        added = [f"A5{i:02}" for i in range(60)]
        with batched_changes():
            for name in added:
                create_person(owner=self.user, display_name=name)

        self._scroll_until(len(self.names) + len(added))

        self.assertEqual(self.page.evaluate(NAMES), sorted(self.names + added))
        self.assertEqual(self.page.evaluate(HEADERS), ["A", "B", "C"])

    def test_an_edit_far_down_keeps_the_contact_on_screen(self):
        self._open()
        self._scroll_until(2 * PAGE_SIZE)
        name = self.names[PAGE_SIZE + 50]
        self.page.locator(ROWS, has_text=name).click()
        field = self.page.locator("#person-panel").get_by_placeholder("Name")
        expect(field).to_have_value(name)

        field.fill(f"{name} bis")
        field.press("Tab")

        expect(self.page.locator(ROWS, has_text=f"{name} bis")).to_be_in_viewport()

    def test_a_row_of_the_second_page_opens_its_contact(self):
        self._open()
        self._scroll_until(PAGE_SIZE + 1)

        self.page.locator(ROWS, has_text=self.names[PAGE_SIZE + 10]).click()

        expect(
            self.page.locator("#person-panel").get_by_placeholder("Name")
        ).to_have_value(self.names[PAGE_SIZE + 10])

    def test_a_search_starts_over_on_its_own_pages(self):
        self._open()
        self._scroll_until(PAGE_SIZE + 1)

        self.page.get_by_placeholder("Search people...").fill("c0")
        expect(self.page.locator(ROWS).first).to_contain_text("C000")

        expect(self.page.locator(ROWS)).to_have_count(PAGE_SIZE)
        self.assertEqual(self.page.evaluate(HEADERS), ["C"])

    def test_a_page_that_fails_can_be_loaded_again(self):
        for failure in (
            lambda route: route.fulfill(status=500),
            lambda route: route.abort("internetdisconnected"),
        ):
            self._fail_then_load(failure)

    def _fail_then_load(self, failure):
        self.page.route("**/people?*offset=*", failure)
        self._open()
        self.page.evaluate(
            "() => { const el = document.getElementById('person-list');"
            " el.scrollTop = el.scrollHeight; }"
        )
        expect(self.page.get_by_text("Could not load more contacts.")).to_have_count(1)

        self.page.unroute("**/people?*offset=*")
        self.page.get_by_role("button", name="Load more").click()

        expect(self.page.locator(ROWS)).not_to_have_count(PAGE_SIZE)
