"""Copying or moving a file into a folder that already holds one with its name."""

from unittest.mock import ANY

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.files.services import tree
from workspace.files.services.names import available_file_name
from workspace.files.tests.operations import outcome_of, run_operation
from workspace.files.tests.stream import told
from workspace.users.serializers import UserSummarySerializer

User = get_user_model()


def _bytes(file_obj):
    file_obj.refresh_from_db()
    with file_obj.content.open("rb") as fh:
        return fh.read()


class AvailableFileNameAvoidingTests(TestCase):
    def test_avoids_names_taken_in_other_folders_too(self):
        user = User.objects.create_user(username="alice", password="pass")
        src = tree.create_folder(user, "Src")
        dst = tree.create_folder(user, "Dst")
        tree.create_file(user, "report.pdf", parent=dst)
        tree.create_file(user, "report (Copy).pdf", parent=src)
        self.assertEqual(
            available_file_name(user, dst, "report.pdf", avoiding=(src,)),
            "report (Copy 2).pdf",
        )


class CopyOnConflictApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.client.force_authenticate(user=self.user)
        self.src = tree.create_folder(self.user, "Src")
        self.dst = tree.create_folder(self.user, "Dst")
        self.source = tree.create_file(
            self.user,
            "report.txt",
            parent=self.src,
            content=ContentFile(b"source", name="report.txt"),
        )
        self.existing = tree.create_file(
            self.user,
            "report.txt",
            parent=self.dst,
            content=ContentFile(b"existing", name="report.txt"),
        )

    def _copy(self, parent, **extra):
        return run_operation(self.client, "copy", [self.source], parent, **extra)

    def _names(self, parent):
        return set(File.objects.filter(parent=parent).values_list("name", flat=True))

    def test_default_keeps_renaming(self):
        response = self._copy(self.dst)
        self.assertEqual(outcome_of(response), ({"renamed": 1}, []))
        self.assertEqual(self._names(self.dst), {"report.txt", "report (Copy).txt"})
        self.assertEqual(_bytes(self.existing), b"existing")

    def test_error_rejects_the_collision(self):
        response = self._copy(self.dst, on_conflict="error")
        self.assertEqual(
            outcome_of(response), ({"failed": 1}, [("report.txt", "name_taken")])
        )
        self.assertEqual(
            response.json()["errors"][0]["message"],
            "The destination already holds an item with this name.",
        )
        self.assertEqual(File.objects.filter(parent=self.dst).count(), 1)

    def test_replace_writes_into_the_existing_file(self):
        response = self._copy(self.dst, on_conflict="replace")
        self.assertEqual(outcome_of(response), ({"replaced": 1}, []))
        self.assertEqual(_bytes(self.existing), b"source")
        self.assertEqual(_bytes(self.source), b"source")
        self.assertNotEqual(self.existing.content.name, self.source.content.name)
        self.assertEqual(File.objects.filter(parent=self.dst).count(), 1)

    def test_replace_without_collision_just_copies(self):
        empty = tree.create_folder(self.user, "Empty")
        response = self._copy(empty, on_conflict="replace")
        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertEqual(self._names(empty), {"report.txt"})

    def test_copy_into_its_own_folder_always_renames(self):
        for mode in ("replace", "error"):
            response = self._copy(self.src, on_conflict=mode)
            self.assertEqual(outcome_of(response), ({"done": 1}, []), mode)
        self.assertEqual(
            self._names(self.src),
            {"report.txt", "report (Copy).txt", "report (Copy 2).txt"},
        )

    def test_unknown_value_is_rejected(self):
        response = self._copy(self.dst, on_conflict="merge")
        self.assertEqual(response.status_code, 400)
        self.assertIn("on_conflict", response.json()["items"]["0"])


class MoveOnConflictApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.client.force_authenticate(user=self.user)
        self.src = tree.create_folder(self.user, "Src")
        self.dst = tree.create_folder(self.user, "Dst")
        self.moved = tree.create_file(
            self.user,
            "report.txt",
            parent=self.src,
            content=ContentFile(b"moved", name="report.txt"),
        )
        self.existing = tree.create_file(
            self.user,
            "report.txt",
            parent=self.dst,
            content=ContentFile(b"existing", name="report.txt"),
        )

    def _move(self, **extra):
        return run_operation(self.client, "move", [self.moved], self.dst, **extra)

    def test_default_rejects_the_collision(self):
        response = self._move()
        self.assertEqual(
            outcome_of(response), ({"failed": 1}, [("report.txt", "name_taken")])
        )
        self.moved.refresh_from_db()
        self.assertEqual(self.moved.parent_id, self.src.pk)

    def test_rename_moves_under_a_free_name(self):
        # Taken in the source folder too: the file is renamed before it moves.
        tree.create_file(self.user, "report (Copy).txt", parent=self.src)
        response = self._move(on_conflict="rename")
        self.assertEqual(outcome_of(response), ({"renamed": 1}, []))
        self.moved.refresh_from_db()
        self.assertEqual(self.moved.parent_id, self.dst.pk)
        self.assertEqual(self.moved.name, "report (Copy 2).txt")
        self.assertEqual(_bytes(self.moved), b"moved")
        self.assertEqual(_bytes(self.existing), b"existing")

    def test_replace_gives_the_existing_file_the_moved_one(self):
        response = self._move(on_conflict="replace")
        self.assertEqual(outcome_of(response), ({"replaced": 1}, []))
        self.assertEqual(_bytes(self.existing), b"moved")
        self.assertFalse(File.objects.filter(pk=self.moved.pk).exists())

    def test_on_conflict_is_ignored_on_a_plain_rename(self):
        other = tree.create_file(self.user, "other.txt", parent=self.dst)
        response = self.client.patch(
            f"/api/v1/files/{other.uuid}",
            {"name": "report.txt", "on_conflict": "rename"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)


class GroupReplaceTests(APITestCase):
    """Replacing a teammate's file: annotated through access, announced to them."""

    def setUp(self):
        from django.contrib.auth.models import Group

        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(username="alice", password="pass")
        self.other = User.objects.create_user(username="bob", password="pass")
        group = Group.objects.create(name="Marketing")
        self.user.groups.add(group)
        self.other.groups.add(group)
        self.client.force_authenticate(user=self.user)
        self.root = tree.create_folder(self.other, "Marketing Files", group=group)
        self.src = tree.create_folder(self.user, "Drafts", parent=self.root)
        self.mine = tree.create_file(
            self.user,
            "plan.txt",
            parent=self.src,
            content=ContentFile(b"mine", name="plan.txt"),
        )
        self.theirs = tree.create_file(
            self.other,
            "plan.txt",
            parent=self.root,
            content=ContentFile(b"theirs", name="plan.txt"),
        )

    def _assert_announced(self):
        from workspace.notifications.models import Notification

        updates = [
            [data for name, data in told(user) if name == "files.file.updated"]
            for user in (self.other, self.user)
        ]
        actor = dict(UserSummarySerializer(self.user).data)
        # Told to the teammate, not to the page that replaced the file.
        self.assertEqual(
            updates,
            [
                [
                    {
                        "uuid": str(self.theirs.pk),
                        "actor": actor,
                        "saved_at": ANY,
                        "converted_from": None,
                        "content_hash": ANY,
                    }
                ],
                [],
            ],
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.other, title__contains="plan.txt"
            ).exists()
        )

    def test_copy_replace_onto_a_teammates_file(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = run_operation(
                self.client, "copy", [self.mine], self.root, on_conflict="replace"
            )
        self.assertEqual(outcome_of(response), ({"replaced": 1}, []))
        self.assertEqual(_bytes(self.theirs), b"mine")
        self._assert_announced()

    def test_move_replace_onto_a_teammates_file(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = run_operation(
                self.client, "move", [self.mine], self.root, on_conflict="replace"
            )
        self.assertEqual(outcome_of(response), ({"replaced": 1}, []))
        self.assertEqual(_bytes(self.theirs), b"mine")
        self.assertFalse(File.objects.filter(pk=self.mine.pk).exists())
        self._assert_announced()
