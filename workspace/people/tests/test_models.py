from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.test import TestCase

from workspace.people.models import Person, PersonList, search_text_for, sort_key_for

User = get_user_model()


class PersonScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.group = Group.objects.create(name="team")

    def test_owner_only_is_valid(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        self.assertIsNotNone(person.uuid)

    def test_group_only_is_valid(self):
        person = Person.objects.create(group=self.group, display_name="Bob")
        self.assertIsNotNone(person.uuid)

    def test_both_scopes_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Person.objects.create(owner=self.user, group=self.group, display_name="Bob")

    def test_no_scope_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Person.objects.create(display_name="Bob")

    def test_linked_user_unique_per_owner(self):
        linked = User.objects.create_user(username="bob", password="x")
        Person.objects.create(owner=self.user, display_name="Bob", linked_user=linked)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Person.objects.create(
                owner=self.user, display_name="Bob 2", linked_user=linked
            )

    def test_linked_user_unique_per_group(self):
        linked = User.objects.create_user(username="bob", password="x")
        Person.objects.create(group=self.group, display_name="Bob", linked_user=linked)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Person.objects.create(
                group=self.group, display_name="Bob 2", linked_user=linked
            )

    def test_same_linked_user_allowed_in_different_scopes(self):
        linked = User.objects.create_user(username="bob", password="x")
        Person.objects.create(owner=self.user, display_name="Bob", linked_user=linked)
        Person.objects.create(group=self.group, display_name="Bob", linked_user=linked)
        self.assertEqual(Person.objects.filter(linked_user=linked).count(), 2)


class SearchTextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")

    def test_search_text_concatenates_lowercased_fields(self):
        person = Person.objects.create(
            owner=self.user,
            display_name="Bob Martin",
            given_name="Bob",
            family_name="Martin",
            organization="ACME",
            emails=[{"value": "Bob@Example.com", "type": "work"}],
            phones=[{"value": "+33 6 12 34 56 78", "type": "cell"}],
        )
        self.assertEqual(
            person.search_text,
            "bob martin bob martin acme bob@example.com +33 6 12 34 56 78",
        )

    def test_search_text_is_folded(self):
        person = Person.objects.create(
            owner=self.user, display_name="Hélène Dupré", organization="Crédit Agricole"
        )
        self.assertEqual(person.search_text, "helene dupre credit agricole")

    def test_search_text_updates_with_update_fields(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        person.display_name = "Robert"
        person.save(update_fields=["display_name", "updated_at"])
        person.refresh_from_db()
        self.assertEqual(person.search_text, "robert")

    def test_another_write_leaves_the_text_of_a_rename_made_meanwhile(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        stale = Person.objects.get(pk=person.pk)
        person.display_name = "Zoe"
        person.save(update_fields=["display_name"])
        stale.has_avatar = True
        stale.save(update_fields=["has_avatar"])
        person.refresh_from_db()
        self.assertEqual(person.search_text, "zoe")

    def test_every_searched_column_updates_the_text(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        for name, value in (
            ("display_name", "Robert"),
            ("given_name", "Bobby"),
            ("family_name", "Martin"),
            ("organization", "ACME"),
            ("emails", [{"value": "bob@example.com", "type": "work"}]),
            ("phones", [{"value": "+33 6 12", "type": "cell"}]),
        ):
            with self.subTest(column=name):
                setattr(person, name, value)
                person.save(update_fields=[name])
                stored = Person.objects.get(pk=person.pk)
                self.assertEqual(stored.search_text, search_text_for(person))

    def test_update_fields_can_be_an_iterator(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        person.organization = "ACME"
        person.save(update_fields=iter(["display_name", "organization"]))
        person.refresh_from_db()
        self.assertEqual(person.organization, "ACME")
        self.assertEqual(person.search_text, "bob acme")

    def test_search_text_holds_every_email(self):
        emails = [{"value": f"address-{i}@example.com"} for i in range(200)]
        person = Person.objects.create(
            owner=self.user, display_name="Bob", emails=emails
        )
        stored = Person.objects.get(pk=person.pk).search_text
        self.assertTrue(stored.endswith("address-199@example.com"))


class SortKeyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")
        self.person = Person.objects.create(owner=self.user, display_name="Bob")

    def _stored(self):
        return bytes(Person.objects.get(pk=self.person.pk).sort_key)

    def test_a_rename_moves_the_contact(self):
        self.person.display_name = "Émile"
        self.person.save(update_fields=["display_name", "updated_at"])
        self.assertEqual(self._stored(), sort_key_for("Émile"))

    def test_another_write_leaves_the_key_of_a_rename_made_meanwhile(self):
        stale = Person.objects.get(pk=self.person.pk)
        self.person.display_name = "Zoe"
        self.person.save(update_fields=["display_name"])
        stale.has_avatar = True
        stale.save(update_fields=["has_avatar"])
        self.assertEqual(self._stored(), sort_key_for("Zoe"))


class PersonListTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="x")

    def test_name_unique_per_owner(self):
        PersonList.objects.create(owner=self.user, name="Family")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PersonList.objects.create(owner=self.user, name="Family")

    def test_deleting_person_removes_membership(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        person_list = PersonList.objects.create(owner=self.user, name="Family")
        person_list.members.add(person)
        person.delete()
        self.assertEqual(person_list.members.count(), 0)

    def test_deleting_list_keeps_persons(self):
        person = Person.objects.create(owner=self.user, display_name="Bob")
        person_list = PersonList.objects.create(owner=self.user, name="Family")
        person_list.members.add(person)
        person_list.delete()
        self.assertTrue(Person.objects.filter(pk=person.pk).exists())
