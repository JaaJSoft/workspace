from importlib import import_module

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.common.tests.migrations import schema_editor_stub
from workspace.people.models import Person
from workspace.people.services.persons import create_person

migration = import_module("workspace.people.migrations.0005_person_sort_key")

User = get_user_model()


class SortKeyMigrationTests(TestCase):
    def test_matches_what_a_save_writes_today(self):
        user = User.objects.create_user(username="alice", password="x")
        names = ("Élodie", "alain", "4Front Studio", "ßeta", "李雷", "😀 Smile")
        saved = {
            person.pk: bytes(person.sort_key)
            for person in (create_person(owner=user, display_name=n) for n in names)
        }
        Person.objects.update(sort_key=b"")

        migration.fill_sort_keys(django_apps, schema_editor_stub())

        filled = {p.pk: bytes(p.sort_key) for p in Person.objects.all()}
        self.assertEqual(filled, saved)
