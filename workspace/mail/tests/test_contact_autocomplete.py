from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.mail.models import MailAccount, MailFolder, MailMessage
from workspace.mail.search import search_contacts
from workspace.mail.services.correspondents import count_correspondents

User = get_user_model()

URL = "/api/v1/mail/recipients"


def _email(suggestion):
    """The address a suggestion writes to first."""
    return suggestion["emails"][0]["value"]


class AutocompleteTestMixin:
    """Common setup for the recipient suggestion tests."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="acuser",
            email="ac@test.com",
            password="pass123",
        )
        self.other_user = User.objects.create_user(
            username="other",
            email="other@test.com",
            password="pass123",
        )

        self.account = MailAccount.objects.create(
            owner=self.user,
            email="me@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="me@example.com",
        )
        self.account.set_password("secret")
        self.account.save()

        self.account2 = MailAccount.objects.create(
            owner=self.user,
            email="me@work.com",
            imap_host="imap.work.com",
            smtp_host="smtp.work.com",
            username="me@work.com",
        )
        self.account2.set_password("secret")
        self.account2.save()

        self.other_account = MailAccount.objects.create(
            owner=self.other_user,
            email="other@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="other@example.com",
        )

        self.inbox = MailFolder.objects.create(
            account=self.account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.inbox2 = MailFolder.objects.create(
            account=self.account2,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )
        self.other_inbox = MailFolder.objects.create(
            account=self.other_account,
            name="INBOX",
            display_name="Inbox",
            folder_type="inbox",
        )

    def _create_message(self, folder=None, account=None, imap_uid=1, **kwargs):
        folder = folder or self.inbox
        account = account or self.account
        defaults = {
            "from_name": "Sender",
            "from_email": "sender@example.com",
            "to_addresses": [{"name": "Me", "email": "me@example.com"}],
            "cc_addresses": [],
            "subject": "Test",
        }
        defaults.update(kwargs)
        message = MailMessage.objects.create(
            account=account,
            folder=folder,
            imap_uid=imap_uid,
            **defaults,
        )
        count_correspondents(account)
        return message


class AuthenticationTests(AutocompleteTestMixin, APITestCase):
    """Unauthenticated requests should be rejected."""

    def test_unauthenticated_returns_403(self):
        resp = self.client.get(URL, {"q": "test"})
        self.assertIn(
            resp.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
        )


class QueryValidationTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def assertRefused(self, query):
        resp = self.client.get(URL, query)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["q"])

    def test_missing_query_is_refused(self):
        self.assertRefused({})

    def test_single_char_is_refused(self):
        self._create_message()
        self.assertRefused({"q": "a"})

    def test_empty_query_is_refused(self):
        self.assertRefused({"q": ""})

    def test_whitespace_query_is_refused(self):
        self.assertRefused({"q": "  "})

    def test_two_characters_are_enough(self):
        self._create_message(from_name="Al", from_email="al@example.com")
        resp = self.client.get(URL, {"q": "al"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([_email(c) for c in resp.json()], ["al@example.com"])


class BasicSearchTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_match_sender_email(self):
        self._create_message(
            from_name="Alice",
            from_email="alice@example.com",
        )
        resp = self.client.get(URL, {"q": "alice"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "alice@example.com")
        self.assertEqual(data[0]["name"], "Alice")

    def test_match_to_address(self):
        self._create_message(
            to_addresses=[{"name": "Bob", "email": "bob@example.com"}],
        )
        resp = self.client.get(URL, {"q": "bob"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "bob@example.com")

    def test_match_cc_address(self):
        self._create_message(
            cc_addresses=[{"name": "Carol", "email": "carol@example.com"}],
        )
        resp = self.client.get(URL, {"q": "carol"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "carol@example.com")

    def test_match_by_name(self):
        self._create_message(
            from_name="Jean-Pierre Dupont",
            from_email="jp@example.com",
        )
        resp = self.client.get(URL, {"q": "dupont"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "jp@example.com")
        self.assertEqual(data[0]["name"], "Jean-Pierre Dupont")

    def test_case_insensitive(self):
        self._create_message(
            from_name="Alice",
            from_email="Alice@Example.COM",
        )
        resp = self.client.get(URL, {"q": "alice"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "alice@example.com")

    def test_no_match_returns_empty(self):
        self._create_message(
            from_name="Alice",
            from_email="alice@example.com",
        )
        resp = self.client.get(URL, {"q": "zzz"})
        self.assertEqual(resp.json(), [])

    def test_sender_name_matches_a_query_typed_without_accents(self):
        self._create_message(
            from_name="François Dupré", from_email="f.dupre@example.com"
        )
        resp = self.client.get(URL, {"q": "francois"})
        self.assertEqual(
            [(c["name"], _email(c)) for c in resp.json()],
            [("François Dupré", "f.dupre@example.com")],
        )

    def test_recipient_name_matches_a_query_typed_without_accents(self):
        self._create_message(
            to_addresses=[{"name": "Hélène Côté", "email": "hc@example.com"}],
        )
        resp = self.client.get(URL, {"q": "helene cote"})
        self.assertEqual([_email(c) for c in resp.json()], ["hc@example.com"])

    def test_accented_capital_matches_its_lowercase(self):
        self._create_message(from_name="Élodie", from_email="e@example.com")
        resp = self.client.get(URL, {"q": "élodie"})
        self.assertEqual([_email(c) for c in resp.json()], ["e@example.com"])


class DeduplicationTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_deduplicates_by_email(self):
        """Same email in multiple messages should appear once."""
        for i in range(5):
            self._create_message(
                imap_uid=100 + i,
                from_name="Alice",
                from_email="alice@example.com",
            )
        resp = self.client.get(URL, {"q": "alice"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["count"], 5)

    def test_deduplicates_case_insensitive(self):
        """alice@example.com and Alice@Example.COM should be the same contact."""
        self._create_message(
            imap_uid=1,
            from_name="Alice",
            from_email="alice@example.com",
        )
        self._create_message(
            imap_uid=2,
            from_name="Alice",
            from_email="Alice@Example.COM",
        )
        resp = self.client.get(URL, {"q": "alice"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["count"], 2)

    def test_keeps_most_frequent_name(self):
        """When same email has different names, keep the most frequent one."""
        self._create_message(
            imap_uid=1,
            from_name="A. Smith",
            from_email="alex@example.com",
        )
        self._create_message(
            imap_uid=2,
            from_name="Alex Smith",
            from_email="alex@example.com",
        )
        self._create_message(
            imap_uid=3,
            from_name="Alex Smith",
            from_email="alex@example.com",
        )
        resp = self.client.get(URL, {"q": "alex"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["name"], "Alex Smith")

    def test_no_name_fallback(self):
        """Contacts with no name should have empty string."""
        self._create_message(
            from_name="",
            from_email="noname@example.com",
        )
        resp = self.client.get(URL, {"q": "noname"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["name"], "")


class FrequencySortTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_sorted_by_frequency_desc(self):
        # bob appears 3 times, alice appears 1 time
        for i in range(3):
            self._create_message(
                imap_uid=10 + i,
                to_addresses=[{"name": "Bob", "email": "bob@freq.com"}],
            )
        self._create_message(
            imap_uid=20,
            to_addresses=[{"name": "Alice", "email": "alice@freq.com"}],
        )
        resp = self.client.get(URL, {"q": "freq.com"})
        data = resp.json()
        self.assertEqual(len(data), 2)
        self.assertEqual(_email(data[0]), "bob@freq.com")
        self.assertEqual(data[0]["count"], 3)
        self.assertEqual(_email(data[1]), "alice@freq.com")
        self.assertEqual(data[1]["count"], 1)

    def test_max_15_results(self):
        for i in range(20):
            self._create_message(
                imap_uid=100 + i,
                from_name=f"User {i}",
                from_email=f"user{i}@search.com",
            )
        resp = self.client.get(URL, {"q": "search.com"})
        data = resp.json()
        self.assertLessEqual(len(data), 15)


class AccountFilterTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_filter_by_account(self):
        self._create_message(
            imap_uid=1,
            account=self.account,
            folder=self.inbox,
            from_name="Alice",
            from_email="alice@filter.com",
        )
        self._create_message(
            imap_uid=2,
            account=self.account2,
            folder=self.inbox2,
            from_name="Bob",
            from_email="bob@filter.com",
        )

        # Without filter: both appear
        resp = self.client.get(URL, {"q": "filter.com"})
        self.assertEqual(len(resp.json()), 2)

        # With account filter: only one
        resp = self.client.get(
            URL, {"q": "filter.com", "account": str(self.account.uuid)}
        )
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(_email(data[0]), "alice@filter.com")

    def test_malformed_account_returns_400(self):
        """A non-UUID account must be rejected with 400 - passing it
        straight to Q(account__uuid=...) crashes deep in Django's UUIDField
        cleaning layer and surfaces as a bare 500."""
        resp = self.client.get(URL, {"q": "whatever", "account": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("account", resp.data)

    def test_other_users_account_derives_no_history_like_an_unknown_one(self):
        import uuid

        self._create_message(
            imap_uid=1,
            account=self.other_account,
            folder=self.other_inbox,
            from_name="Secret",
            from_email="secret@hidden.com",
        )
        hidden = self.client.get(
            URL, {"q": "secret", "account": str(self.other_account.uuid)}
        )
        unknown = self.client.get(URL, {"q": "secret", "account": str(uuid.uuid4())})
        self.assertEqual(hidden.json(), [])
        self.assertEqual(
            (hidden.status_code, hidden.content), (unknown.status_code, unknown.content)
        )

    def test_other_user_messages_not_visible(self):
        """Messages from another user's account should never appear."""
        self._create_message(
            imap_uid=1,
            account=self.other_account,
            folder=self.other_inbox,
            from_name="Secret",
            from_email="secret@hidden.com",
        )
        resp = self.client.get(URL, {"q": "secret"})
        self.assertEqual(resp.json(), [])


class DeletedMessageTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_deleted_messages_excluded(self):
        self._create_message(
            from_name="Deleted",
            from_email="deleted@example.com",
            deleted_at=timezone.now(),
        )
        resp = self.client.get(URL, {"q": "deleted"})
        self.assertEqual(resp.json(), [])


class CorrespondentsTableTests(AutocompleteTestMixin, APITestCase):
    """The history comes from the correspondents, counted ahead of time."""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def _suggested(self, query, **params):
        data = self.client.get(URL, {"q": query, **params}).json()
        return [(row["name"], _email(row), row["count"]) for row in data]

    def test_no_message_is_read(self):
        self._create_message(from_name="Alice", from_email="alice@example.com")
        for place, search in (
            ("composer", lambda word: self.client.get(URL, {"q": word})),
            ("palette", lambda word: search_contacts(word, self.user, 10)),
        ):
            for word in ("alice", "treasurer"):
                with (
                    self.subTest(place=place, word=word),
                    CaptureQueriesContext(connection) as queries,
                ):
                    search(word)
                self.assertTrue(
                    any("mail_mailcorrespondent" in q["sql"] for q in queries)
                )
                self.assertEqual(
                    [q["sql"] for q in queries if "mail_mailmessage" in q["sql"]], []
                )

    def test_an_address_of_two_accounts_adds_up_under_its_most_used_name(self):
        for uid in (1, 2):
            self._create_message(
                imap_uid=uid, from_name="Bob Martin", from_email="bob@x.com"
            )
        self._create_message(
            self.inbox2, self.account2, from_name="Bobby", from_email="bob@x.com"
        )
        self.assertEqual(self._suggested("bob"), [("Bob Martin", "bob@x.com", 3)])
        self.assertEqual(
            self._suggested("bob", account=str(self.account2.uuid)),
            [("Bobby", "bob@x.com", 1)],
        )

    def test_the_name_one_account_uses_finds_the_whole_address(self):
        for uid in (1, 2):
            self._create_message(
                imap_uid=uid, from_name="Bob Martin", from_email="bob@x.com"
            )
        self._create_message(
            folder=self.inbox2,
            account=self.account2,
            from_name="Bobby",
            from_email="bob@x.com",
        )
        self.assertEqual(self._suggested("bobby"), [("Bob Martin", "bob@x.com", 3)])

    def test_an_account_without_a_name_for_the_address_leaves_the_others(self):
        for uid in (1, 2):
            self._create_message(imap_uid=uid, from_name="", from_email="bob@x.com")
        self._create_message(
            self.inbox2, self.account2, from_name="Bobby", from_email="bob@x.com"
        )
        self.assertEqual(self._suggested("bob"), [("Bobby", "bob@x.com", 3)])

    def test_as_many_messages_puts_the_latest_first(self):
        now = timezone.now()
        for uid, (email, date) in enumerate(
            (
                ("undated@tie.com", None),
                ("old@tie.com", now - timedelta(days=9)),
                ("recent@tie.com", now),
            )
        ):
            self._create_message(
                imap_uid=uid, from_name="", from_email=email, date=date
            )
        self.assertEqual(
            [email for _name, email, _count in self._suggested("tie.com")],
            ["recent@tie.com", "old@tie.com", "undated@tie.com"],
        )

    def test_addresses_listed_above_take_no_room_from_the_history(self):
        from workspace.people.services.persons import create_person

        for i in range(16):
            for uid in (1, 2) if i == 0 else (1,):
                MailMessage.objects.create(
                    account=self.account,
                    folder=self.inbox,
                    imap_uid=i * 10 + uid,
                    from_email=f"user{i}@room.com",
                )
        count_correspondents(self.account)
        create_person(
            owner=self.user,
            display_name="Known",
            emails=[{"value": "user0@room.com", "type": "work"}],
        )
        data = self.client.get(URL, {"q": "room.com"}).json()
        self.assertEqual([row["type"] for row in data], ["person"] + ["history"] * 15)
        self.assertEqual(len({_email(row) for row in data}), 16)


class MultipleFieldMatchTests(AutocompleteTestMixin, APITestCase):
    """Test that contacts are found across from/to/cc in a single message."""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_matches_across_fields(self):
        self._create_message(
            from_name="From User",
            from_email="from@multi.com",
            to_addresses=[{"name": "To User", "email": "to@multi.com"}],
            cc_addresses=[{"name": "Cc User", "email": "cc@multi.com"}],
        )
        resp = self.client.get(URL, {"q": "multi.com"})
        emails = {_email(c) for c in resp.json()}
        self.assertEqual(emails, {"from@multi.com", "to@multi.com", "cc@multi.com"})

    def test_post_filter_excludes_non_matching_contacts(self):
        """If a message matches via its sender, to_addresses contacts that
        don't match the query themselves should not appear."""
        self._create_message(
            from_name="Alice Target",
            from_email="alice@example.com",
            to_addresses=[{"name": "Unrelated", "email": "nobody@other.com"}],
        )
        resp = self.client.get(URL, {"q": "alice"})
        data = resp.json()
        emails = [_email(c) for c in data]
        self.assertIn("alice@example.com", emails)
        self.assertNotIn("nobody@other.com", emails)


class ResponseFormatTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def test_response_fields(self):
        self._create_message(
            from_name="Test User",
            from_email="test@format.com",
        )
        resp = self.client.get(URL, {"q": "test@format"})
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(
            data[0],
            {
                "type": "history",
                "name": "Test User",
                "emails": [{"value": "test@format.com", "type": ""}],
                "person": None,
                "user": None,
                "avatar_url": None,
                "count": 1,
            },
        )

    def test_every_suggestion_carries_the_same_keys(self):
        from workspace.people.services.persons import create_person

        User.objects.create_user(
            username="shape", password="x", email="shape@corp.com", first_name="Shape"
        )
        create_person(
            owner=self.user,
            display_name="Shape Person",
            emails=[{"value": "shape@friends.org", "type": "home"}],
        )
        self._create_message(from_name="Shape Sender", from_email="shape@vendor.com")

        data = self.client.get(URL, {"q": "shape"}).json()

        self.assertEqual([d["type"] for d in data], ["person", "account", "history"])
        for suggestion in data:
            self.assertEqual(
                set(suggestion),
                {"type", "name", "emails", "person", "user", "avatar_url", "count"},
            )


class AddressBookTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)

    def _person(self, name, *emails, **scope):
        from workspace.people.services.persons import create_person

        scope = scope or {"owner": self.user}
        return create_person(
            display_name=name,
            emails=[{"value": value, "type": kind} for value, kind in emails],
            **scope,
        )

    def test_persons_come_before_history(self):
        self._create_message(from_name="Alice History", from_email="alice@old.com")
        person = self._person("Alice Martin", ("alice@new.com", "work"))
        data = self.client.get(URL, {"q": "alice"}).json()
        self.assertEqual([d["type"] for d in data], ["person", "history"])
        self.assertEqual(data[0]["person"], str(person.uuid))
        self.assertEqual(data[0]["name"], "Alice Martin")
        self.assertIsNone(data[0]["user"])
        self.assertEqual(data[0]["count"], 0)
        self.assertEqual(_email(data[1]), "alice@old.com")

    def test_person_offers_every_email_matching_one_first(self):
        self._person(
            "Alice Martin", ("alice@work.com", "work"), ("ally@home.org", "home")
        )
        data = self.client.get(URL, {"q": "home.org"}).json()
        self.assertEqual(
            data[0]["emails"],
            [
                {"value": "ally@home.org", "type": "home"},
                {"value": "alice@work.com", "type": "work"},
            ],
        )

    def test_person_matches_a_query_typed_without_accents(self):
        person = self._person("Hélène Dupré", ("helene@acme.com", "work"))
        data = self.client.get(URL, {"q": "dupre"}).json()
        self.assertEqual([d["person"] for d in data], [str(person.uuid)])

    def test_person_email_matching_an_accented_query_comes_first(self):
        self._person(
            "José Martin", ("alt@example.com", "home"), ("jose@work.com", "work")
        )
        data = self.client.get(URL, {"q": "josé"}).json()
        self.assertEqual(
            [e["value"] for e in data[0]["emails"]],
            ["jose@work.com", "alt@example.com"],
        )

    def test_person_without_email_is_skipped(self):
        self._person("Alice Phoneonly")
        self.assertEqual(self.client.get(URL, {"q": "phoneonly"}).json(), [])

    def test_group_persons_are_included(self):
        from django.contrib.auth.models import Group

        team = Group.objects.create(name="team")
        self.user.groups.add(team)
        self._person("Team Alice", ("alice@team.com", "work"), group=team)
        data = self.client.get(URL, {"q": "alice"}).json()
        self.assertEqual(data[0]["type"], "person")

    def test_someone_elses_persons_are_hidden(self):
        self._person(
            "Secret Alice", ("alice@secret.com", "work"), owner=self.other_user
        )
        self.assertEqual(self.client.get(URL, {"q": "secret"}).json(), [])

    def test_history_row_of_a_person_address_is_dropped(self):
        self._create_message(from_name="Alice", from_email="Alice@New.com")
        self._person("Alice Martin", ("alice@new.com", "work"))
        data = self.client.get(URL, {"q": "alice"}).json()
        self.assertEqual([d["type"] for d in data], ["person"])

    def test_history_survives_account_filter(self):
        """The account filter narrows history only, never the address book."""
        self._person("Alice Martin", ("alice@new.com", "work"))
        data = self.client.get(
            URL, {"q": "alice", "account": str(self.account2.uuid)}
        ).json()
        self.assertEqual([d["type"] for d in data], ["person"])


class DirectoryTests(AutocompleteTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.user)
        self.carol = User.objects.create_user(
            username="carol",
            password="x",
            email="carol@corp.com",
            first_name="Carol",
            last_name="Danvers",
        )

    def test_account_matched_on_name(self):
        data = self.client.get(URL, {"q": "danvers"}).json()
        self.assertEqual(
            data,
            [
                {
                    "type": "account",
                    "name": "Carol Danvers",
                    "emails": [{"value": "carol@corp.com", "type": ""}],
                    "person": None,
                    "user": {
                        "id": self.carol.pk,
                        "username": "carol",
                        "first_name": "Carol",
                        "last_name": "Danvers",
                        "avatar_url": f"/api/v1/users/{self.carol.pk}/avatar",
                    },
                    "avatar_url": None,
                    "count": 0,
                }
            ],
        )

    def test_account_matched_on_email(self):
        data = self.client.get(URL, {"q": "corp.com"}).json()
        self.assertEqual([d["user"]["id"] for d in data], [self.carol.pk])

    def test_requesting_user_and_users_without_email_are_left_out(self):
        User.objects.create_user(username="acnomail", password="x")
        self.assertEqual(self.client.get(URL, {"q": "ac"}).json(), [])

    def test_accounts_sit_between_persons_and_history(self):
        from workspace.people.services.persons import create_person

        create_person(
            owner=self.user,
            display_name="Carla",
            emails=[{"value": "carla@friends.org", "type": "home"}],
        )
        self._create_message(from_name="Carlos", from_email="carlos@vendor.com")
        data = self.client.get(URL, {"q": "car"}).json()
        self.assertEqual([d["type"] for d in data], ["person", "account", "history"])

    def test_account_linked_to_a_listed_person_is_dropped(self):
        from workspace.people.services.persons import create_person

        create_person(
            owner=self.user,
            display_name="Captain Carol",
            emails=[{"value": "captain@marvel.com", "type": "work"}],
            linked_user=self.carol,
        )
        data = self.client.get(URL, {"q": "carol"}).json()
        self.assertEqual([d["type"] for d in data], ["person"])
        self.assertEqual(data[0]["user"]["id"], self.carol.pk)
        self.assertEqual(data[0]["user"]["username"], "carol")

    def test_history_row_of_an_account_address_is_dropped(self):
        self._create_message(from_name="Carol", from_email="carol@corp.com")
        data = self.client.get(URL, {"q": "carol"}).json()
        self.assertEqual([d["type"] for d in data], ["account"])
