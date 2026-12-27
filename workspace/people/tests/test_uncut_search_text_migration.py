from importlib import import_module

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.common.tests.migrations import schema_editor_stub
from workspace.people.models import Person
from workspace.people.services.persons import create_person

migration = import_module("workspace.people.migrations.0006_uncut_person_search_text")

User = get_user_model()


class UncutSearchTextMigrationTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="alice", password="x")
        self.person = create_person(
            owner=user,
            display_name="Zoé Straße",
            organization="Crédit",
            emails=[
                {"value": f"Address-{i}@Example.com", "type": "work"} for i in range(80)
            ],
            phones=[{"value": "+33 6 12", "type": "cell"}],
        )
        self.saved = self.person.search_text
        self.assertGreater(len(self.saved), 1024)

    def _stored(self):
        return Person.objects.get(pk=self.person.pk).search_text

    def test_a_cut_text_becomes_what_a_save_writes_today(self):
        Person.objects.update(search_text=self.saved[:1024])

        migration.rebuild_cut_texts(django_apps, schema_editor_stub())

        self.assertEqual(self._stored(), self.saved)

    def test_rollback_cuts_the_text_back_to_the_column(self):
        migration.cut_texts(django_apps, schema_editor_stub())

        self.assertEqual(self._stored(), self.saved[:1024])
