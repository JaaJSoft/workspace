from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings

from workspace.files.models import FileScan, Tag
from workspace.files.services import trash, tree
from workspace.files.services.hard_delete import delete_for_good
from workspace.files.services.marks import set_favorite
from workspace.files.services.scanning.base import ScanVerdict
from workspace.files.services.scanning.override import mark_safe
from workspace.files.services.scanning.scan import scan_and_record
from workspace.files.services.tags import merge_tags, tag_files, untag_files
from workspace.files.services.tree_versions import marks_tag, tree_tag

from .tree_versions import TreeVersionAssertions

User = get_user_model()


class _Scanner:
    def __init__(self, status):
        self.status = status

    def scan(self, stream, *, name=""):
        stream.read()
        return ScanVerdict(status=self.status, signature="Unit.Test")


class TreeVersionTests(TreeVersionAssertions, TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.team_root = tree.create_folder(
            owner=self.alice, name="Team", group=self.team
        )
        self.mine = tree_tag(owner_id=self.alice.pk)
        self.bobs = tree_tag(owner_id=self.bob.pk)
        self.teams = tree_tag(group_id=self.team.pk)

    def _file(self, name="a.txt", parent=None):
        return tree.create_file(
            owner=self.alice,
            name=name,
            parent=parent,
            content=ContentFile(b"hello", name=name),
        )

    def test_a_file_created_moves_its_owners_tree_alone(self):
        with self.assertMoves(self.mine), self.assertStill(self.bobs, self.teams):
            self._file()

    def test_a_file_created_in_a_group_folder_moves_the_groups_tree(self):
        with self.assertMoves(self.teams), self.assertStill(self.mine):
            self._file(parent=self.team_root)

    def test_a_rename_moves_the_tree(self):
        f = self._file()

        with self.assertMoves(self.mine):
            tree.rename(f, "b.txt", acting_user=self.alice)

    def test_trashing_and_restoring_move_the_tree(self):
        f = self._file()

        with self.assertMoves(self.mine):
            trash.soft_delete(f, acting_user=self.alice)
        with self.assertMoves(self.mine):
            trash.restore(f, acting_user=self.alice)

    def test_a_move_to_another_tree_moves_both(self):
        f = self._file()

        with self.assertMoves(self.mine, self.teams):
            tree.move(f, self.team_root, acting_user=self.alice)

    def test_a_move_within_the_tree_moves_it(self):
        f = self._file()
        folder = tree.create_folder(owner=self.alice, name="Folder")

        with self.assertMoves(self.mine), self.assertStill(self.teams):
            tree.move(f, folder, acting_user=self.alice)

    def test_a_deletion_for_good_moves_the_tree(self):
        f = self._file(parent=self.team_root)

        with self.assertMoves(self.teams), self.assertStill(self.mine):
            delete_for_good(f, acting_user=self.alice)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantine_verdict_and_its_override_move_the_tree(self):
        f = self._file()

        with self.assertMoves(self.mine):
            scan_and_record(f, _Scanner(FileScan.Status.INFECTED))
        with self.assertMoves(self.mine):
            mark_safe(FileScan.objects.get(file=f), user=self.alice)

    def test_a_file_shared_leaves_the_tree_alone(self):
        from workspace.files.models import FileShare
        from workspace.files.services.sharing import share_file

        f = self._file()

        with self.assertStill(self.mine, self.bobs):
            share_file(
                f,
                target_user=self.bob,
                permission=FileShare.Permission.READ_ONLY,
                acting_user=self.alice,
            )


class MarksVersionTests(TreeVersionAssertions, TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.file = tree.create_file(
            owner=self.alice, name="a.txt", content=ContentFile(b"x", name="a.txt")
        )
        self.summer = Tag.objects.create(owner=self.alice, name="Summer")
        self.marks = marks_tag(self.alice.pk)
        self.bobs = marks_tag(self.bob.pk)

    def test_tagging_and_untagging_move_the_tag_owners_marks(self):
        with self.assertMoves(self.marks), self.assertStill(self.bobs):
            tag_files(self.summer, [self.file.pk])
        with self.assertMoves(self.marks):
            untag_files(self.summer, [self.file.pk])

    def test_a_merge_moves_the_marks(self):
        holidays = Tag.objects.create(owner=self.alice, name="Holidays")
        tag_files(self.summer, [self.file.pk])

        with self.assertMoves(self.marks):
            merge_tags(self.summer, holidays)

    def test_a_favorite_moves_the_marks_of_who_starred(self):
        with self.assertMoves(self.marks), self.assertStill(self.bobs):
            set_favorite(self.alice, [self.file.pk], True)
        with self.assertMoves(self.marks):
            set_favorite(self.alice, [self.file.pk], False)

    def test_the_tag_api_moves_the_marks(self):
        self.client.force_login(self.alice)

        with self.assertMoves(self.marks):
            response = self.client.put(
                f"/api/v1/files/{self.file.pk}/tags/{self.summer.pk}"
            )
        self.assertEqual(response.status_code, 204, response.content)
        with self.assertMoves(self.marks):
            response = self.client.delete(
                f"/api/v1/files/{self.file.pk}/tags/{self.summer.pk}"
            )
        self.assertEqual(response.status_code, 204, response.content)

    def test_the_batch_api_moves_the_marks(self):
        self.client.force_login(self.alice)

        with self.assertMoves(self.marks):
            response = self.client.post(
                "/api/v1/files/batch",
                {
                    "action": "tag",
                    "uuids": [str(self.file.pk)],
                    "data": {"tag": str(self.summer.pk)},
                },
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content)
