from datetime import UTC, datetime, timedelta
from unittest.mock import patch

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

# A clock that reads the fourth of November, at noon UTC.
NOON = datetime(2026, 11, 4, 12, tzinfo=UTC)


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

    def _sections(self, **params):
        response = self.client.get("/people", params, HTTP_X_ALPINE_REQUEST="true")
        return [
            (header, [p.display_name for p in group])
            for header, group in response.context["groups_of_persons"]
        ]

    def _added_at(self, person, when):
        Person.objects.filter(pk=person.pk).update(created_at=when)

    def test_by_name_by_default_under_letters(self):
        response, names = self._names()
        self.assertEqual(names, ["Anna", "Bob", "Carol", "Dan"])
        self.assertContains(response, 'data-section="A"')
        self.assertEqual(response.context["sort"], "name")

    @patch("django.utils.timezone.now", return_value=NOON)
    def test_recently_added_newest_first_under_periods(self, _now):
        eve = create_person(owner=self.user, display_name="Eve")
        self._added_at(eve, datetime(2026, 10, 20, tzinfo=UTC))
        fred = create_person(owner=self.user, display_name="Fred")
        self._added_at(fred, datetime(2026, 9, 15, tzinfo=UTC))
        gail = create_person(owner=self.user, display_name="Gail")
        self._added_at(gail, datetime(2025, 9, 15, tzinfo=UTC))
        self.assertEqual(
            self._sections(sort="recently_added"),
            [
                ("Today", ["Carol"]),
                ("Yesterday", ["Anna"]),
                ("Last 7 days", ["Dan", "Bob"]),
                ("Last 30 days", ["Eve"]),
                ("September 2026", ["Fred"]),
                ("September 2025", ["Gail"]),
            ],
        )

    @patch(
        "django.utils.timezone.now", return_value=datetime(2026, 11, 4, 16, tzinfo=UTC)
    )
    def test_periods_follow_the_users_day_not_the_servers(self, _now):
        # 16:00 UTC is already the fifth in Tokyo. 15:30 UTC is the fifth
        # there too, 14:00 UTC the evening of the fourth: by the UTC date
        # both were added today.
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self._added_at(self.anna, datetime(2026, 11, 4, 15, 30, tzinfo=UTC))
        self._added_at(self.carol, datetime(2026, 11, 4, 14, tzinfo=UTC))
        self.assertEqual(
            self._sections(sort="recently_added")[:2],
            [("Today", ["Anna"]), ("Yesterday", ["Carol"])],
        )

    @patch("django.utils.timezone.now", return_value=NOON)
    def test_a_month_header_is_written_in_the_users_language(self, _now):
        set_setting(self.user, "core", "language", "fr")
        self._added_at(self.carol, datetime(2026, 9, 15, tzinfo=UTC))
        self.assertEqual(
            self._sections(sort="recently_added")[-1], ("Septembre 2026", ["Carol"])
        )

    def test_most_contacted_under_message_counts(self):
        self.counts = {
            "anna@x.com": 3,
            "bob@home.com": 60,
            "bob@work.com": 40,
            "carol@x.com": 12,
        }
        self.assertEqual(
            self._sections(sort="most_contacted"),
            [
                ("100 messages or more", ["Bob"]),
                ("10 to 99 messages", ["Carol"]),
                ("1 to 9 messages", ["Anna"]),
                ("No messages", ["Dan"]),
            ],
        )

    def test_most_contacted_adds_up_every_address_of_a_contact(self):
        self.counts = {"anna@x.com": 3, "bob@home.com": 2, "bob@work.com": 2}
        response, names = self._names(sort="most_contacted")
        self.assertEqual(names, ["Bob", "Anna", "Carol", "Dan"])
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

    def test_the_sorted_orders_render_without_a_query_per_person(self):
        for sort in ("recently_added", "most_contacted"):
            with self.subTest(sort=sort):
                self._names(sort=sort)  # the session's first-request writes
                with CaptureQueriesContext(connection) as few:
                    self._names(sort=sort)
                for i in range(5):
                    linked = User.objects.create_user(
                        username=f"{sort}{i}", password="x"
                    )
                    create_person(
                        group=self.team,
                        display_name=f"More {i}",
                        emails=_emails(f"{sort}{i}@x.com"),
                        linked_user=linked,
                    )
                with CaptureQueriesContext(connection) as many:
                    self._names(sort=sort)
                self.assertEqual(len(few.captured_queries), len(many.captured_queries))
