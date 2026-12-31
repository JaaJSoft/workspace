"""The data migration that gives the default folders a colour that is a class."""

import importlib

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.common.tests.migrations import schema_editor_stub
from workspace.files.models import File
from workspace.files.services import tree

migration = importlib.import_module(
    "workspace.files.migrations.0092_default_folder_color_classes"
)

User = get_user_model()


class DefaultFolderColorMigrationTests(TestCase):
    def test_a_bare_token_becomes_the_class_and_the_rest_is_left_alone(self):
        user = User.objects.create_user(username="mig", password="x")
        expected = {
            "primary": "text-primary",
            "success": "text-success",
            "text-error": "text-error",
            None: None,
        }
        folders = {
            color: tree.create_folder(user, f"Folder {color}", color=color)
            for color in expected
        }

        migration.tokens_to_classes(apps, schema_editor_stub())
        migration.tokens_to_classes(apps, schema_editor_stub())

        for before, after in expected.items():
            with self.subTest(color=before):
                self.assertEqual(File.objects.get(pk=folders[before].pk).color, after)
