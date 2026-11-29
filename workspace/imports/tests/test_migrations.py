from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

from workspace.imports.models import ImportConnection, ImportJob

User = get_user_model()

migration = import_module("workspace.imports.migrations.0006_name_and_book_groups")
EDITOR = SimpleNamespace(connection=connection)


class BookGroupsMigrationTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="alice", password="pw")
        self.conn = ImportConnection.objects.create(
            owner=user, provider="webdav", name="Cloud"
        )

    def _job(self, options):
        return ImportJob.objects.create(
            connection=self.conn,
            kinds=["contacts"],
            options=options,
            status=ImportJob.Status.COMPLETED,
        )

    def test_books_are_renamed_both_ways(self):
        old = {
            "files": {"source_path": "/"},
            "contacts": {
                "books": [
                    {"id": "/contacts", "target": "mine"},
                    {"id": "/team", "target": "group:7"},
                ]
            },
        }
        job = self._job(old)
        files_only = self._job({"files": {"source_path": "/Photos"}})

        migration.name_books_by_group(apps, EDITOR)
        job.refresh_from_db()
        self.assertEqual(
            job.options,
            {
                "files": {"source_path": "/"},
                "contacts": {
                    "books": [
                        {"remote_id": "/contacts", "group": None},
                        {"remote_id": "/team", "group": 7},
                    ]
                },
            },
        )
        files_only.refresh_from_db()
        self.assertEqual(files_only.options, {"files": {"source_path": "/Photos"}})

        migration.name_books_by_target(apps, EDITOR)
        job.refresh_from_db()
        self.assertEqual(job.options, old)

    def test_a_job_already_in_the_new_form_is_left_alone(self):
        new = {"contacts": {"books": [{"remote_id": "/contacts", "group": 3}]}}
        job = self._job(new)
        migration.name_books_by_group(apps, EDITOR)
        job.refresh_from_db()
        self.assertEqual(job.options, new)
