"""The folder a module creates for the user, under a name they may have used."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.test import TestCase

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import trash, tree
from workspace.files.services.default_folders import (
    default_folder_name,
    ensure_default_folder,
    find_default_folder,
)

User = get_user_model()


class DefaultFolderTests(IsolatedMediaRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="p")

    def _file(self, name, parent=None):
        return tree.create_file(
            self.user, name, parent=parent, content=ContentFile(b"x", name=name)
        )

    def _ensure(self, parent=None):
        return ensure_default_folder(
            self.user, "Reports", parent, icon="folder", color="text-info"
        )

    def test_a_missing_folder_is_created_once(self):
        self.assertIsNone(find_default_folder(self.user, "Reports"))

        folder = self._ensure()

        self.assertEqual((folder.name, folder.color), ("Reports", "text-info"))
        self.assertEqual(self._ensure().pk, folder.pk)

    def test_a_folder_in_another_case_is_adopted(self):
        existing = tree.create_folder(self.user, "rePORTS")

        self.assertEqual(self._ensure().pk, existing.pk)
        existing.refresh_from_db()
        self.assertEqual(existing.name, "rePORTS")

    def test_a_file_holding_the_name_sends_the_folder_to_a_free_one(self):
        held = self._file("reports")

        folder = self._ensure()

        self.assertEqual(folder.name, "Reports (Copy)")
        self.assertEqual(folder.node_type, File.NodeType.FOLDER)
        held.refresh_from_db()
        self.assertEqual(held.name, "reports")

    def test_the_folder_made_beside_a_file_is_found_again(self):
        # Two first visits side by side each ask for it before either stored
        # which folder it is.
        self._file("Reports")

        self.assertEqual(self._ensure().pk, self._ensure().pk)

    def test_a_file_taking_the_name_meanwhile_is_not_the_folder(self):
        self._file("Reports")

        with patch(
            "workspace.files.services.default_folders.default_folder_name",
            return_value="Reports",
        ):
            self.assertIsNone(find_default_folder(self.user, "Reports"))

    def test_the_free_name_skips_every_one_a_file_holds(self):
        self._file("Reports")
        self._file("Reports (Copy)")

        self.assertEqual(self._ensure().name, "Reports (Copy 2)")

    def test_a_name_that_only_starts_the_same_is_in_nobodys_way(self):
        self._file("Reports 2026")

        self.assertEqual(default_folder_name(self.user, "Reports"), "Reports")

    def test_what_is_elsewhere_does_not_hold_the_name(self):
        parent = tree.create_folder(self.user, "Work")
        self._file("Reports", parent=parent)
        trash.soft_delete(self._file("Reports"), acting_user=self.user)
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        tree.create_folder(self.user, "Reports", group=family)
        bob = User.objects.create_user(username="bob", password="p")
        tree.create_folder(bob, "Reports")

        self.assertIsNone(find_default_folder(self.user, "Reports"))
        self.assertEqual(default_folder_name(self.user, "Reports"), "Reports")
        self.assertEqual(self._ensure(parent).name, "Reports (Copy)")
