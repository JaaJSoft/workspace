from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from workspace.people.message_counts import message_count_registry
from workspace.people.models import Person
from workspace.people.services.lists import add_members, create_list
from workspace.people.services.persons import create_person
from workspace.users.services.settings import set_setting

User = get_user_model()

HEADER = 'data-letter="'


def _emails(*addresses):
    return [{"type": "work", "value": address} for address in addresses]


class ListSortTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="alice", password="x")
        self.team = Group.objects.create(name="team")
        self.user.groups.add(self.team)
        self.client.force_login(self.user)
        self.counts = {}
        self.asked = []
        message_count_registry.register(self._count)
        self.addCleanup(message_count_registry.unregister, self._count)

        self.anna = create_person(
            owner=self.user, display_name="Anna", emails=_emails("anna@x.com")
        )
        self.bob = create_person(
            owner=self.user,
            display_name="Bob",
            emails=_emails("bob@home.com", "Bob@Work.com"),
        )
        self.carol = create_person(
            group=self.team, display_name="Carol", emails=_emails("carol@x.com")
        )
        self.dan = create_person(owner=self.user, display_name="Dan")
        start = datetime(2026, 11, 1, tzinfo=UTC)
        for days, person in enumerate((self.bob, self.dan, self.anna, self.carol)):
            Person.objects.filter(pk=person.pk).update(
                created_at=start + timedelta(days=days)
            )

    def tearDown(self):
        cache.clear()

    def _count(self, user, addresses):
        self.asked.append((user, set(addresses)))
        return {a: n for a, n in self.counts.items() if a in addresses}

    def _names(self, **params):
        response = self.client.get("/people", params, HTTP_X_ALPINE_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        return response, [
            p.display_name
            for _, group in response.context["groups_of_persons"]
            for p in group
        ]

    def test_by_name_by_default_with_letter_headers(self):
        response, names = self._names()
        self.assertEqual(names, ["Anna", "Bob", "Carol", "Dan"])
        self.assertContains(response, HEADER)
        self.assertEqual(response.context["sort"], "name")

    def test_recently_added_newest_first_without_headers(self):
        response, names = self._names(sort="recently_added")
        self.assertEqual(names, ["Carol", "Anna", "Dan", "Bob"])
        self.assertNotContains(response, HEADER)

    def test_most_contacted_adds_up_every_address_of_a_contact(self):
        self.counts = {"anna@x.com": 3, "bob@home.com": 2, "bob@work.com": 2}
        response, names = self._names(sort="most_contacted")
        self.assertEqual(names, ["Bob", "Anna", "Carol", "Dan"])
        self.assertNotContains(response, HEADER)
        self.assertContains(response, 'data-message-count="4"')
        self.assertContains(response, 'data-message-count="3"')
        self.assertNotContains(response, 'data-message-count="0"')

    def test_most_contacted_asks_for_the_listed_addresses_lowercased(self):
        self._names(sort="most_contacted", scope="mine")
        self.assertEqual(
            self.asked, [(self.user, {"anna@x.com", "bob@home.com", "bob@work.com"})]
        )

    def test_contacts_never_written_to_follow_by_name(self):
        self.counts = {"carol@x.com": 1}
        _, names = self._names(sort="most_contacted")
        self.assertEqual(names, ["Carol", "Anna", "Bob", "Dan"])

    def test_a_failing_counter_leaves_the_list_by_name(self):
        def broken(user, addresses):
            raise RuntimeError("down")

        message_count_registry.register(broken)
        self.addCleanup(message_count_registry.unregister, broken)
        self.counts = {"dan@x.com": 1}
        with self.assertLogs("workspace.people.message_counts", "ERROR"):
            _, names = self._names(sort="most_contacted")
        self.assertEqual(names, ["Anna", "Bob", "Carol", "Dan"])

    def test_the_saved_order_applies_when_the_request_names_none(self):
        set_setting(self.user, "people", "sort", "recently_added")
        response = self.client.get("/people")
        self.assertEqual(response.context["sort"], "recently_added")
        self.assertContains(response, 'value="recently_added" selected')
        _, names = self._names()
        self.assertEqual(names, ["Carol", "Anna", "Dan", "Bob"])

    def test_the_order_asked_for_wins_over_the_saved_one(self):
        set_setting(self.user, "people", "sort", "recently_added")
        _, names = self._names(sort="name")
        self.assertEqual(names, ["Anna", "Bob", "Carol", "Dan"])

    def test_an_unknown_order_falls_back_to_the_saved_one(self):
        set_setting(self.user, "people", "sort", "recently_added")
        response, names = self._names(sort="shoe_size")
        self.assertEqual(response.context["sort"], "recently_added")
        self.assertEqual(names, ["Carol", "Anna", "Dan", "Bob"])

    def test_search_scope_and_list_filter_every_order(self):
        family = create_list(owner=self.user, name="Family")
        add_members(family, [self.anna, self.bob])
        self.counts = {"anna@x.com": 1, "bob@home.com": 5}
        for sort in ("name", "recently_added", "most_contacted"):
            with self.subTest(sort=sort):
                self.assertEqual(self._names(sort=sort, q="carol")[1], ["Carol"])
                self.assertEqual(
                    self._names(sort=sort, scope=f"group:{self.team.id}")[1], ["Carol"]
                )
                self.assertCountEqual(
                    self._names(sort=sort, list=str(family.uuid))[1], ["Anna", "Bob"]
                )

    def test_an_empty_result_shows_the_empty_state_in_every_order(self):
        for sort in ("name", "recently_added", "most_contacted"):
            with self.subTest(sort=sort):
                response, names = self._names(sort=sort, q="nobody")
                self.assertEqual(names, [])
                self.assertContains(response, "No contact matches")

    def test_most_contacted_renders_without_a_query_per_person(self):
        self._names(sort="most_contacted")  # the session's first-request writes
        with CaptureQueriesContext(connection) as few:
            self._names(sort="most_contacted")
        for i in range(5):
            linked = User.objects.create_user(username=f"linked{i}", password="x")
            create_person(
                group=self.team,
                display_name=f"More {i}",
                emails=_emails(f"more{i}@x.com"),
                linked_user=linked,
            )
        with CaptureQueriesContext(connection) as many:
            self._names(sort="most_contacted")
        self.assertEqual(len(few.captured_queries), len(many.captured_queries))
