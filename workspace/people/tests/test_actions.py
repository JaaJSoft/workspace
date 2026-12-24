import uuid
from itertools import groupby
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from workspace.mail.models import MailAccount
from workspace.people.actions import PersonActionRegistry, actions_for
from workspace.people.actions.base import ActionCategory
from workspace.people.actions.contact import dialable
from workspace.people.services.persons import create_person

User = get_user_model()


def ids(actions):
    return [a["id"] for a in actions]


class PersonActionRegistryTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.person = create_person(owner=self.alice, display_name="Bob")

    def offered(self):
        return actions_for(self.alice, [self.person])[str(self.person.uuid)]

    def test_without_groups_no_move(self):
        self.assertEqual(
            ids(self.offered()), ["edit", "add_to_list", "export", "qrcode", "delete"]
        )

    def test_with_groups_move_offered(self):
        self.alice.groups.add(Group.objects.create(name="team"))
        self.assertIn("move", ids(self.offered()))

    def test_unlink_only_when_linked(self):
        self.person.linked_user = self.bob
        self.assertIn("unlink_user", ids(self.offered()))

    def test_delete_is_bulk_and_danger(self):
        delete = next(a for a in self.offered() if a["id"] == "delete")
        self.assertTrue(delete["bulk"])
        self.assertEqual(delete["category"], "danger")

    def test_each_category_is_one_run_whatever_module_registered_the_action(self):
        categories = [a.category for a in PersonActionRegistry.all()]
        self.assertEqual([c for c, _ in groupby(categories)], list(ActionCategory))


class ContactActionTests(APITestCase):
    """The actions that reach a contact: offered with a link to follow only."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")

    def offered(self, **fields):
        person = create_person(owner=self.alice, display_name="Bob", **fields)
        actions = actions_for(self.alice, [person])[str(person.uuid)]
        return {a["id"]: a for a in actions if a["category"] == "contact"}

    def urls(self, action):
        return [t["url"] for t in action["targets"]]

    def add_mail_account(self, **fields):
        return MailAccount.objects.create(
            owner=self.alice,
            email="alice@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
            username="alice",
            **fields,
        )

    def test_a_bare_contact_offers_none(self):
        self.add_mail_account()
        self.assertEqual(self.offered(), {})

    def test_every_action_in_menu_order(self):
        self.add_mail_account()
        offered = self.offered(
            emails=[{"value": "bob@example.com", "type": "work"}],
            phones=[{"value": "0612345678", "type": "cell"}],
            addresses=[{"city": "Lyon", "type": "home"}],
            linked_user=self.bob,
        )
        self.assertEqual(
            list(offered),
            ["write_email", "call", "send_message", "invite_to_event", "open_map"],
        )

    def test_an_action_reads_shorter_on_a_button(self):
        offered = self.offered(
            phones=[{"value": "0612345678", "type": "cell"}],
            addresses=[{"city": "Lyon", "type": "home"}],
        )
        self.assertEqual(offered["open_map"]["short_label"], "Map")
        self.assertEqual(offered["call"]["short_label"], "Call")

    def test_write_email_needs_an_active_mail_account(self):
        emails = [{"value": "bob@example.com", "type": "work"}]
        self.assertNotIn("write_email", self.offered(emails=emails))
        account = self.add_mail_account(is_active=False)
        self.assertNotIn("write_email", self.offered(emails=emails))
        account.is_active = True
        account.save(update_fields=["is_active"])
        self.assertIn("write_email", self.offered(emails=emails))

    def test_write_email_has_one_target_per_address(self):
        self.add_mail_account()
        action = self.offered(
            emails=[
                {"value": "bob+x@example.com", "type": "work"},
                {"value": "b@home.org", "type": "home"},
            ]
        )["write_email"]
        self.assertEqual(
            action["targets"],
            [
                {
                    "url": "/mail?compose=bob%2Bx%40example.com",
                    "label": "bob+x@example.com",
                    "hint": "Work",
                    "kind": "emails",
                    "entry": {"value": "bob+x@example.com"},
                },
                {
                    "url": "/mail?compose=b%40home.org",
                    "label": "b@home.org",
                    "hint": "Home",
                    "kind": "emails",
                    "entry": {"value": "b@home.org"},
                },
            ],
        )

    def test_call_leaves_out_a_fax_and_what_cannot_be_dialed(self):
        action = self.offered(
            phones=[
                {"value": "01 02 03 04 05", "type": "fax"},
                {"value": "ask reception", "type": "work"},
                {"value": "+33 (0)6 12 34 56 78", "type": "cell"},
            ]
        )["call"]
        self.assertEqual(self.urls(action), ["tel:+33612345678"])
        self.assertNotIn("call", self.offered(phones=[{"value": "1", "type": "fax"}]))

    def test_a_number_that_is_also_a_fax_is_linked_from_the_phone_alone(self):
        number = "01 02 03 04 05"
        action = self.offered(
            phones=[
                {"value": number, "type": "work"},
                {"value": number, "type": "fax"},
            ]
        )["call"]
        self.assertEqual(
            [target["entry"] for target in action["targets"]],
            [{"value": number, "type": "work"}],
        )

    def test_dialable(self):
        for written, dialed in [
            ("06.12-34 56/78", "0612345678"),
            ("tel:+1-555-0100;ext=12", "+15550100"),
            ("555 0100 ext. 12", "5550100"),
            ("555 0100 x12", "5550100"),
            ("(0)1 02", "0102"),
            ("*100#", "*100#"),
            ("1-800-TAXI", ""),
            ("+", ""),
            ("", ""),
        ]:
            with self.subTest(written):
                self.assertEqual(dialable(written), dialed)

    def test_a_hash_in_a_number_is_escaped(self):
        action = self.offered(phones=[{"value": "*100#", "type": "other"}])["call"]
        self.assertEqual(self.urls(action), ["tel:*100%23"])

    def test_open_map_searches_the_whole_address_on_one_line(self):
        action = self.offered(
            addresses=[
                {
                    "street": "1 rue de l'Église\nBât. B",
                    "postal_code": "69001",
                    "city": "Lyon",
                    "region": "",
                    "country": "France",
                    "type": "home",
                }
            ]
        )["open_map"]
        [target] = action["targets"]
        self.assertEqual(
            target["label"], "1 rue de l'Église Bât. B, 69001 Lyon, France"
        )
        url = urlsplit(target["url"])
        self.assertEqual(url.netloc, "www.openstreetmap.org")
        self.assertEqual(parse_qs(url.query), {"query": [target["label"]]})

    def test_send_message_goes_to_an_active_account_of_someone_else(self):
        action = self.offered(linked_user=self.bob)["send_message"]
        self.assertEqual(self.urls(action), [f"/chat?dm={self.bob.pk}"])
        self.assertNotIn("send_message", self.offered(linked_user=self.alice))

    def test_a_deactivated_account_takes_no_message(self):
        self.bob.is_active = False
        self.bob.save(update_fields=["is_active"])
        offered = self.offered(linked_user=self.bob)
        self.assertNotIn("send_message", offered)
        self.assertNotIn("invite_to_event", offered)

    def test_invite_follows_what_the_calendar_can_resolve(self):
        emails = [{"value": "bob@example.com", "type": "work"}]
        self.assertIn("invite_to_event", self.offered(emails=emails))
        # The organizer is not their own guest, whatever address they wrote down.
        self.assertNotIn(
            "invite_to_event", self.offered(emails=emails, linked_user=self.alice)
        )

    def test_invite_names_the_contact(self):
        person = create_person(
            owner=self.alice, display_name="Bob", linked_user=self.bob
        )
        actions = actions_for(self.alice, [person])[str(person.uuid)]
        invite = next(a for a in actions if a["id"] == "invite_to_event")
        self.assertEqual(
            self.urls(invite), [f"/calendar?action=new-event&person={person.uuid}"]
        )


class PersonActionsEndpointTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="x")
        self.bob = User.objects.create_user(username="bob", password="x")
        self.team = Group.objects.create(name="team")
        self.client.force_authenticate(self.alice)
        self.mine = create_person(owner=self.alice, display_name="Mine")
        self.bobs = create_person(owner=self.bob, display_name="Bobs")

    def test_returns_map(self):
        response = self.client.post(
            "/api/v1/people/available-actions",
            {"uuids": [str(self.mine.uuid)]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            ids(response.data[str(self.mine.uuid)]),
            ["edit", "add_to_list", "export", "qrcode", "delete"],
        )

    def test_the_cost_does_not_follow_the_number_of_contacts(self):
        def ask(count):
            persons = [
                create_person(
                    owner=self.alice,
                    display_name=f"P{i}",
                    linked_user=User.objects.create_user(username=f"u{count}-{i}"),
                )
                for i in range(count)
            ]
            with CaptureQueriesContext(connection) as queries:
                self.client.post(
                    "/api/v1/people/available-actions",
                    {"uuids": [str(person.uuid) for person in persons]},
                    format="json",
                )
            return len(queries)

        self.assertEqual(ask(1), ask(6))

    def test_group_member_gets_move(self):
        self.alice.groups.add(self.team)
        response = self.client.post(
            "/api/v1/people/available-actions",
            {"uuids": [str(self.mine.uuid)]},
            format="json",
        )
        self.assertIn("move", ids(response.data[str(self.mine.uuid)]))

    def test_a_contact_out_of_reach_has_no_action_like_one_that_does_not_exist(self):
        """One stale uuid does not cost the rest of the list its answer."""
        absent = uuid.uuid4()
        asked = [self.mine.uuid, self.bobs.uuid, absent]
        response = self.client.post(
            "/api/v1/people/available-actions",
            {"uuids": [str(person) for person in asked]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.data), [str(person) for person in asked])
        self.assertTrue(response.data[str(self.mine.uuid)])
        self.assertEqual(response.data[str(self.bobs.uuid)], [])
        self.assertEqual(response.data[str(absent)], [])

    def test_malformed_is_400(self):
        response = self.client.post(
            "/api/v1/people/available-actions", {"uuids": ["x"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/api/v1/people/available-actions", {"uuids": []}, format="json"
        )
        self.assertEqual(response.status_code, 400)
