import re
from itertools import batched
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escapejs

from workspace.core.module_registry import registry
from workspace.people.message_counts import message_count_registry
from workspace.people.models import Person
from workspace.people.sections import PersonSection, section_registry
from workspace.people.services.lists import add_members, create_list
from workspace.people.services.persons import create_person, update_person
from workspace.people.ui.views import PAGE_SIZE

User = get_user_model()

HEADER_RE = r'<div[^>]*data-section="([^"]+)"'
ROW_NAME_RE = r'<span class="[^"]*font-medium truncate">([^<]*)</span>'
TEST_TEMPLATES = Path(__file__).parent / "templates"


class PeopleModuleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@test.com", password="pass123"
        )

    def test_module_is_registered(self):
        module = registry.get("people")
        self.assertIsNotNone(module)
        self.assertEqual(module.url, "/people")

    def test_index_requires_login(self):
        response = self.client.get(reverse("people_ui:index"))
        self.assertEqual(response.status_code, 302)

    def test_index_renders(self):
        self.client.force_login(self.user)
        response = self.client.get("/people")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "People")


class PeopleIndexTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.team = Group.objects.create(name="team")
        self.user.groups.add(self.team)
        self.client.force_login(self.user)
        self.bob = create_person(owner=self.user, display_name="Bob Martin")
        self.carol = create_person(
            group=self.team, display_name="Carol Team", organization="ACME"
        )
        self.family = create_list(owner=self.user, name="Family")
        add_members(self.family, [self.bob])

    def test_page_lists_persons_and_sidebar(self):
        response = self.client.get("/people")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bob Martin")
        self.assertContains(response, "Carol Team")
        self.assertContains(response, "Family")
        self.assertEqual(
            [g for g in response.context["groups_data"] if g["id"] == self.team.id],
            [{"id": self.team.id, "name": "team", "person_count": 1}],
        )
        self.assertContains(response, 'id="person-list"')

    def test_a_group_without_contacts_counts_zero(self):
        empty = Group.objects.create(name="empty")
        self.user.groups.add(empty)
        response = self.client.get("/people")
        counts = {g["name"]: g["person_count"] for g in response.context["groups_data"]}
        self.assertEqual(counts, {"empty": 0, "team": 1})

    def test_page_carries_the_personal_count_for_the_export_dialog(self):
        response = self.client.get("/people")
        self.assertEqual(response.context["mine_count"], 1)
        self.assertContains(response, 'id="people-mine-count-data"')

    def test_fragment_under_alpine_request(self):
        response = self.client.get(
            "/people", {"q": "carol"}, HTTP_X_ALPINE_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Carol Team")
        self.assertNotContains(response, "Bob Martin")
        self.assertNotContains(response, "<html")

    def test_search_ignores_accents(self):
        create_person(owner=self.user, display_name="Léa Fréchette")
        response = self.client.get(
            "/people", {"q": "frechette"}, HTTP_X_ALPINE_REQUEST="true"
        )
        self.assertContains(response, "Léa Fréchette")
        self.assertNotContains(response, "Bob Martin")

    def test_scope_and_list_filters(self):
        response = self.client.get("/people", {"scope": f"group:{self.team.id}"})
        self.assertContains(response, "Carol Team")
        self.assertNotContains(response, "Bob Martin")
        response = self.client.get("/people", {"list": str(self.family.uuid)})
        self.assertContains(response, "Bob Martin")
        self.assertNotContains(response, "Carol Team")

    def test_bad_filters_are_ignored(self):
        response = self.client.get("/people", {"list": "nope", "scope": "group:999"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bob Martin")
        # Only the filters the listing honoured are echoed back, or the page
        # would reopen filtered by something it never applied.
        self.assertEqual(response.context["scope"], "")
        self.assertEqual(response.context["list_uuid"], "")

    def test_sidebar_lists_carry_their_scope(self):
        group_list = create_list(group=self.team, name="Clients")
        response = self.client.get("/people")
        scopes = {
            entry["name"]: entry["scope"] for entry in response.context["lists_data"]
        }
        self.assertEqual(scopes["Family"], "mine")
        self.assertEqual(scopes["Clients"], f"group:{self.team.id}")
        self.assertEqual(group_list.group, self.team)

    def _swap_rows(self):
        response = self.client.get("/people", HTTP_X_ALPINE_REQUEST="true")
        persons = [
            p for _, group in response.context["groups_of_persons"] for p in group
        ]
        return response, persons

    def _add_rich_persons(self, count, prefix="rich"):
        for i in range(count):
            linked = User.objects.create_user(
                username=f"{prefix}-user{i}", password="x"
            )
            create_person(
                group=self.team,
                display_name=f"{prefix} {i}",
                emails=[{"type": "work", "value": f"{prefix}{i}@example.com"}],
                notes="long notes " * 50,
                linked_user=linked,
                has_avatar=True,
            )

    def test_list_swap_leaves_the_columns_rows_do_not_render(self):
        self._add_rich_persons(1)
        response, persons = self._swap_rows()
        self.assertContains(response, "rich0@example.com")
        self.assertContains(response, 'username="rich-user0"')
        self.assertContains(response, 'title="team"')
        for person in persons:
            self.assertLessEqual(
                {"notes", "extra_properties", "phones", "addresses", "search_text"},
                person.get_deferred_fields(),
            )

    def test_list_rows_render_without_a_query_per_person(self):
        self._add_rich_persons(2)
        self._swap_rows()  # fills the per-user caches, which a cold request reads
        with CaptureQueriesContext(connection) as few:
            self._swap_rows()
        self._add_rich_persons(4, prefix="more")
        with CaptureQueriesContext(connection) as many:
            self._swap_rows()
        self.assertEqual(len(few.captured_queries), len(many.captured_queries))

    def test_unreachable_list_is_ignored(self):
        stranger = User.objects.create_user(username="mallory", password="x")
        foreign = create_list(owner=stranger, name="Theirs")
        response = self.client.get("/people", {"list": str(foreign.uuid)})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bob Martin")
        self.assertEqual(response.context["list_uuid"], "")


class PersonLetterGroupingTests(TestCase):
    """One header per letter, accent-folded, with ``#`` last.

    The database collation is not the bucketing function: SQLite sorts
    BINARY (`Zoe` before `alain`) and PostgreSQL interleaves accents, so a
    listing ordered by the database and grouped in Python splits a letter
    into several headers.
    """

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.client.force_login(self.user)
        for name in ("4Front Studio", "alain", "Zoe", "Élodie", "Eddy"):
            create_person(owner=self.user, display_name=name)

    def _sections(self, response):
        """[(letter, [display_name, ...]), ...] in the order they render."""
        parts = re.split(HEADER_RE, response.content.decode())
        return [
            (letter, re.findall(ROW_NAME_RE, chunk))
            for letter, chunk in batched(parts[1:], 2, strict=False)
        ]

    def test_headers_are_unique_folded_and_hash_last(self):
        response = self.client.get("/people")
        sections = self._sections(response)
        self.assertEqual([letter for letter, _ in sections], ["A", "E", "Z", "#"])
        by_letter = dict(sections)
        self.assertEqual(by_letter["A"], ["alain"])
        self.assertEqual(by_letter["E"], ["Eddy", "Élodie"])
        self.assertEqual(by_letter["Z"], ["Zoe"])
        self.assertEqual(by_letter["#"], ["4Front Studio"])

    def test_the_order_within_and_between_letters(self):
        for name in (
            "Émile",
            "eddy b",
            "Eddy-A",
            "ßeta",
            "Sven",
            "Tom",
            "Жанна",
            "李雷",
            "(none)",
            "😀 Smile",
            "_x",
        ):
            create_person(owner=self.user, display_name=name)
        self.assertEqual(
            self._sections(self.client.get("/people")),
            [
                ("A", ["alain"]),
                ("E", ["Eddy", "eddy b", "Eddy-A", "Élodie", "Émile"]),
                ("S", ["Sven"]),
                ("SS", ["ßeta"]),
                ("T", ["Tom"]),
                ("Z", ["Zoe"]),
                ("Ж", ["Жанна"]),
                ("李", ["李雷"]),
                ("#", ["(none)", "4Front Studio", "_x", "😀 Smile"]),
            ],
        )


class PersonListPagingTests(TestCase):
    """A page of contacts at a time, whatever the size of the address book."""

    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.client.force_login(self.user)
        self.counts = {}
        message_count_registry.register(self._count)
        self.addCleanup(message_count_registry.unregister, self._count)

    def _count(self, user, addresses):
        return {a: n for a, n in self.counts.items() if a in addresses}

    def _get(self, url, params=None):
        return self.client.get(url, params, HTTP_X_ALPINE_REQUEST="true")

    def _add(self, *names):
        return [create_person(owner=self.user, display_name=name) for name in names]

    def _walk(self, page_size, **params):
        """What following every next page renders, one list per page."""
        pages = []
        with patch("workspace.people.ui.views.PAGE_SIZE", page_size):
            response = self._get("/people", params)
            while True:
                html = response.content.decode()
                pages.append(
                    (re.findall(HEADER_RE, html), re.findall(ROW_NAME_RE, html))
                )
                next_url = response.context["next_url"]
                if not next_url:
                    return pages
                response = self._get(next_url)

    def test_the_page_and_a_search_render_one_page_of_rows(self):
        self._add(*(f"Contact {i:03}" for i in range(PAGE_SIZE + 20)))
        for response in (
            self.client.get("/people"),
            self._get("/people", {"q": "contact"}),
        ):
            rows = re.findall(ROW_NAME_RE, response.content.decode())
            self.assertEqual(rows, [f"Contact {i:03}" for i in range(PAGE_SIZE)])
            rest = self._get(response.context["next_url"])
            rows = re.findall(ROW_NAME_RE, rest.content.decode())
            self.assertEqual(rows[0], f"Contact {PAGE_SIZE:03}")
            self.assertEqual(len(rows), 20)
            self.assertEqual(rest.context["next_url"], "")

    def test_a_list_of_exactly_one_page_has_no_next_one(self):
        self._add("Ann", "Bob")
        self.assertEqual(len(self._walk(2)), 1)

    def test_no_header_repeats_across_a_page_boundary(self):
        self._add("alain", "Élodie", "Eddy", "Emma", "Eve", "Zoe", "4Front", "_x")
        self.assertEqual(
            self._walk(3),
            [
                (["A", "E"], ["alain", "Eddy", "Emma"]),
                (["Z"], ["Eve", "Élodie", "Zoe"]),
                (["#"], ["4Front", "_x"]),
            ],
        )

    def test_a_header_starting_on_a_page_boundary_is_shown(self):
        self._add("Ann", "Bob")
        self.assertEqual(self._walk(1), [(["A"], ["Ann"]), (["B"], ["Bob"])])

    def test_every_order_reaches_every_contact_once(self):
        people = self._add(*(f"P{i}" for i in range(7)))
        for i, person in enumerate(people):
            update_person(person, emails=[{"type": "work", "value": f"p{i}@x.com"}])
        self.counts = {"p5@x.com": 40, "p2@x.com": 12, "p6@x.com": 3}
        expected = {
            "name": ["P0", "P1", "P2", "P3", "P4", "P5", "P6"],
            "recently_added": ["P6", "P5", "P4", "P3", "P2", "P1", "P0"],
            "most_contacted": ["P5", "P2", "P6", "P0", "P1", "P3", "P4"],
        }
        for sort, names in expected.items():
            with self.subTest(sort=sort):
                pages = self._walk(2, sort=sort)
                self.assertEqual([len(rows) for _, rows in pages], [2, 2, 2, 1])
                self.assertEqual([name for _, rows in pages for name in rows], names)
                headers = [header for found, _ in pages for header in found]
                self.assertEqual(len(headers), len(set(headers)))

    def test_the_next_page_keeps_the_filters(self):
        team = Group.objects.create(name="team")
        self.user.groups.add(team)
        for name in ("Ann & co", "Anne", "Annie"):
            create_person(group=team, display_name=name)
        self._add("Anna")
        pages = self._walk(1, q="ann", scope=f"group:{team.id}")
        self.assertEqual(
            [name for _, rows in pages for name in rows],
            ["Ann &amp; co", "Anne", "Annie"],
        )

    def _rows(self, response):
        return re.findall(ROW_NAME_RE, response.content.decode())

    @patch("workspace.people.ui.views.PAGE_SIZE", 2)
    def test_a_page_under_rows_that_moved_sends_the_list_from_its_top(self):
        def added(people):
            self._add("Abe")

        def one_moves_up(people):
            update_person(people["Eve"], display_name="Al")

        def one_for_another(people):
            # The last row shown keeps its place.
            update_person(people["Ann"], display_name="Zed")
            update_person(people["Dan"], display_name="Aby")

        def deleted(people):
            people["Ann"].delete()

        for change, expected in (
            (added, ["Abe", "Ann", "Bob", "Cid"]),
            (one_moves_up, ["Al", "Ann", "Bob", "Cid"]),
            (one_for_another, ["Aby", "Bob", "Cid", "Eve"]),
            (deleted, ["Bob", "Cid", "Dan", "Eve"]),
        ):
            with self.subTest(change=change.__name__):
                Person.objects.all().delete()
                people = self._add("Ann", "Bob", "Cid", "Dan", "Eve")
                first = self._get("/people")
                self.assertEqual(self._rows(first), ["Ann", "Bob"])
                change({person.display_name: person for person in people})
                response = self._get(first.context["next_url"])
                self.assertEqual(self._rows(response), expected)
                self.assertContains(response, "data-from-top")
                self.assertContains(response, f'data-section="{expected[0][0]}"')

    @patch("workspace.people.ui.views.PAGE_SIZE", 2)
    def test_a_change_below_the_rows_shown_leaves_them_alone(self):
        *_, eve = self._add("Ann", "Bob", "Cid", "Dan", "Eve")
        first = self._get("/people")
        eve.delete()
        response = self._get(first.context["next_url"])
        self.assertEqual(self._rows(response), ["Cid", "Dan"])
        self.assertNotContains(response, "data-from-top")

    @patch("workspace.people.ui.views.PAGE_SIZE", 2)
    def test_a_contact_counted_again_meanwhile_is_not_skipped(self):
        for i, person in enumerate(self._add("P0", "P1", "P2", "P3", "P4")):
            update_person(person, emails=[{"type": "work", "value": f"p{i}@x.com"}])
        self.counts = {f"p{i}@x.com": 50 - i for i in range(5)}
        first = self._get("/people", {"sort": "most_contacted"})
        self.assertEqual(self._rows(first), ["P0", "P1"])
        self.counts["p4@x.com"] = 90
        second = self._get(first.context["next_url"])
        self.assertEqual(self._rows(second), ["P4", "P0", "P1", "P2"])

    @patch("workspace.people.ui.views.PAGE_SIZE", 2)
    def test_a_count_that_changes_a_header_above_sends_the_list_from_its_top(self):
        for i, person in enumerate(self._add("P0", "P1", "P2")):
            update_person(person, emails=[{"type": "work", "value": f"p{i}@x.com"}])
        self.counts = {"p0@x.com": 50, "p1@x.com": 9, "p2@x.com": 8}
        next_url = self._get("/people", {"sort": "most_contacted"}).context["next_url"]

        # Another count under the same header is no reason to send it all again.
        self.counts["p0@x.com"] = 51
        self.assertEqual(self._rows(self._get(next_url)), ["P2"])

        self.counts.update({"p1@x.com": 12, "p2@x.com": 11})
        response = self._get(next_url)
        self.assertEqual(self._rows(response), ["P0", "P1", "P2"])
        self.assertContains(response, 'data-section="10 to 99 messages"', count=1)

    @patch("workspace.people.ui.views.PAGE_SIZE", 1)
    def test_rows_lost_between_ranking_and_reading_leave_a_next_page(self):
        ann, _ = self._add("Ann", "Bob")
        read = QuerySet.in_bulk

        def deleted_first(queryset, uuids):
            ann.delete()
            return read(queryset, uuids)

        with patch.object(QuerySet, "in_bulk", deleted_first):
            first = self._get("/people")
        self.assertEqual(self._rows(first), [])
        self.assertNotContains(first, "No contacts yet.")
        self.assertEqual(self._rows(self._get(first.context["next_url"])), ["Bob"])

    @patch("workspace.people.ui.views.PAGE_SIZE", 2)
    def test_a_refresh_renders_as_many_rows_as_it_is_asked_for(self):
        self._add("Ann", "Bob", "Cid", "Dan", "Eve", "Fay")
        response = self._get("/people", {"rows": 4})
        self.assertEqual(self._rows(response), ["Ann", "Bob", "Cid", "Dan"])
        rest = self._get(response.context["next_url"])
        self.assertEqual(self._rows(rest), ["Eve", "Fay"])
        for rows in ("1", "nope", "-4"):
            with self.subTest(rows=rows):
                response = self._get("/people", {"rows": rows})
                self.assertEqual(self._rows(response), ["Ann", "Bob"])

    @patch("workspace.people.ui.views.PAGE_SIZE", 1)
    def test_a_page_emptied_meanwhile_does_not_say_the_list_is_empty(self):
        _, bob = self._add("Ann", "Bob")
        next_url = self._get("/people").context["next_url"]
        bob.delete()
        response = self._get(next_url)
        self.assertEqual(self._rows(response), [])
        self.assertNotContains(response, "No contacts yet.")

    def test_an_unreadable_offset_starts_at_the_top(self):
        self._add("Ann")
        for offset in ("nope", "-1", "9" * 30):
            with self.subTest(offset=offset):
                response = self._get("/people", {"offset": offset})
                self.assertContains(response, "Ann")

    def test_the_whole_page_always_starts_at_the_top(self):
        self._add("Ann", "Bob")
        response = self.client.get("/people", {"offset": 1, "section": "A"})
        self.assertContains(response, "Ann")
        self.assertContains(response, 'data-section="A"')


class PersonPanelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.other = User.objects.create_user(username="bob", password="x")
        self.client.force_login(self.user)
        self.person = create_person(
            owner=self.user,
            display_name="Bob Martin",
            emails=[{"value": "bob@acme.com", "type": "work"}],
        )
        self.hidden = create_person(owner=self.other, display_name="Hidden")

    def tearDown(self):
        section_registry.unregister("fake")

    def test_panel_renders_person_and_actions(self):
        response = self.client.get(f"/people/{self.person.uuid}/panel")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bob Martin")
        self.assertContains(response, 'id="person-panel-data"')
        self.assertContains(response, 'id="person-panel-actions"')
        self.assertContains(response, '"id": "delete"')

    def test_panel_unreachable_is_404(self):
        response = self.client.get(f"/people/{self.hidden.uuid}/panel")
        self.assertEqual(response.status_code, 404)

    def test_panel_offers_only_the_lists_of_the_person_scope(self):
        family = create_list(owner=self.user, name="Family")
        add_members(family, [self.person])
        create_list(owner=self.user, name="Work")
        team = Group.objects.create(name="team")
        self.user.groups.add(team)
        create_list(group=team, name="Teammates")

        response = self.client.get(f"/people/{self.person.uuid}/panel")
        offered = {
            entry["name"]: entry["member"] for entry in response.context["lists_data"]
        }
        # A list only accepts members of its own scope, so a team list is not
        # offered for a personal contact, whatever the user can otherwise see.
        self.assertNotIn("Teammates", offered)
        self.assertIs(offered["Family"], True)
        self.assertIs(offered["Work"], False)

    def test_one_swap_target_in_the_page_and_in_the_fragment(self):
        # alpine-ajax replaces the first element carrying the id; a second one
        # would be swapped around silently.
        page = self.client.get("/people")
        self.assertEqual(page.content.decode().count('id="person-panel"'), 1)
        fragment = self.client.get(f"/people/{self.person.uuid}/panel")
        self.assertEqual(fragment.content.decode().count('id="person-panel"'), 1)

    def test_panel_includes_registered_sections(self):
        section_registry.register(
            PersonSection(
                slug="fake",
                label="Fake section",
                icon="star",
                template="people/tests/hello.html",
            )
        )
        with self.settings(
            TEMPLATES=[
                {
                    **settings.TEMPLATES[0],
                    "DIRS": [*settings.TEMPLATES[0]["DIRS"], TEST_TEMPLATES],
                }
            ]
        ):
            response = self.client.get(f"/people/{self.person.uuid}/panel")
        self.assertContains(response, "Fake section")
        self.assertContains(response, "Hello Bob Martin")

    def test_page_loads_the_scripts_of_the_registered_sections(self):
        # The panel is swapped in, and a script arriving with it never runs.
        section_registry.register(
            PersonSection(
                slug="fake",
                label="Fake section",
                icon="star",
                template="people/tests/hello.html",
                scripts=("people/tests/fake_section.js",),
            )
        )
        page = self.client.get("/people")
        self.assertContains(page, "people/tests/fake_section.js", count=1)

    def test_deep_link_with_a_malformed_uuid_opens_nothing(self):
        # The shell would otherwise ask /people/<garbage>/panel, get a 404 and
        # leave an empty panel open behind an error toast.
        response = self.client.get("/people", {"person": "nope"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["panel_person_uuid"], "")
        self.assertContains(response, "initialPerson: ''")

    def test_deep_link_opens_panel(self):
        response = self.client.get("/people", {"person": str(self.person.uuid)})
        # The config object goes through |escapejs, which escapes every hyphen
        # of the uuid: the browser reads the literal back as the uuid, but the
        # rendered source never carries the bare one.
        self.assertContains(response, f"initialPerson: '{escapejs(self.person.uuid)}'")
