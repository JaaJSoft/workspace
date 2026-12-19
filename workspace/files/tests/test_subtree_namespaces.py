"""A folder's subtree is its own namespace, never every row sharing its path.

``path`` is only unique within one user's personal tree or one group's tree,
so two folders in different trees can carry the same path.
"""

import io
import zipfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.services import bucket_usage, trash, tree
from workspace.files.services.quota import subtree_bytes

User = get_user_model()


def _file(owner, name, parent, data=b"data"):
    return tree.create_file(
        owner, name, parent=parent, content=ContentFile(data, name=name)
    )


class PersonalTreesSharingAPathTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.alice_docs = tree.create_folder(self.alice, "Docs")
        self.bob_docs = tree.create_folder(self.bob, "Docs")
        self.bob_file = _file(self.bob, "x.txt", self.bob_docs)

    def test_trashing_a_folder_leaves_another_users_same_path_alone(self):
        trash.soft_delete(self.alice_docs, acting_user=self.alice)

        self.bob_file.refresh_from_db()
        self.assertIsNone(self.bob_file.deleted_at)

    def test_renaming_a_folder_leaves_another_users_same_path_alone(self):
        tree.rename(self.alice_docs, "Papers", acting_user=self.alice)

        self.bob_file.refresh_from_db()
        self.assertEqual(self.bob_file.path, "Docs/x.txt")

    def test_restoring_a_folder_leaves_another_users_trash_alone(self):
        trashed_at = timezone.now()
        trash.trash_subtree(self.alice_docs, deleted_at=trashed_at)
        trash.trash_subtree(self.bob_docs, deleted_at=trashed_at)

        trash.restore(self.alice_docs, acting_user=self.alice)

        self.bob_file.refresh_from_db()
        self.assertEqual(self.bob_file.deleted_at, trashed_at)

    def test_subtree_bytes_counts_only_the_folders_own_files(self):
        _file(self.alice, "a.txt", self.alice_docs, b"12")

        self.assertEqual(subtree_bytes(self.alice_docs, include_trashed=True), 2)


class GroupTreeSharingAPathTests(TestCase):
    """A group root folder and a member's personal folder of the same name."""

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.group = Group.objects.create(name="Team")
        self.alice.groups.add(self.group)
        self.bob.groups.add(self.group)
        self.group_root = tree.create_folder(self.alice, "Team", group=self.group)
        self.group_docs = tree.create_folder(self.alice, "Docs", parent=self.group_root)
        personal_team = tree.create_folder(self.alice, "Team")
        personal_docs = tree.create_folder(self.alice, "Docs", parent=personal_team)
        self.personal_file = _file(self.alice, "x.txt", personal_docs)

    def test_trashing_a_group_folder_leaves_a_personal_same_path_alone(self):
        trash.soft_delete(self.group_docs, acting_user=self.alice)

        self.personal_file.refresh_from_db()
        self.assertIsNone(self.personal_file.deleted_at)

    def test_moving_a_group_folder_out_leaves_a_personal_same_path_alone(self):
        target = tree.create_folder(self.bob, "Inbox")

        tree.move(self.group_docs, target, acting_user=self.bob)

        self.personal_file.refresh_from_db()
        self.assertEqual(self.personal_file.owner_id, self.alice.id)
        self.assertEqual(self.personal_file.path, "Team/Docs/x.txt")

    def test_moving_a_folder_into_the_group_leaves_a_personal_same_path_alone(self):
        personal_team = self.personal_file.parent.parent
        same_path = tree.create_folder(self.alice, "Specs", parent=personal_team)
        mine = _file(self.alice, "mine.txt", same_path)
        other = tree.create_folder(self.alice, "Other")
        moved = tree.create_folder(self.alice, "Specs", parent=other)
        moved_file = _file(self.alice, "moved.txt", moved)

        tree.move(moved, self.group_root, acting_user=self.alice)

        mine.refresh_from_db()
        self.assertIsNone(mine.group_id)
        self.assertEqual(mine.path, "Team/Specs/mine.txt")
        moved_file.refresh_from_db()
        self.assertEqual(moved_file.group_id, self.group.id)
        self.assertEqual(moved_file.path, "Team/Specs/moved.txt")

    def test_moving_a_group_folder_out_hands_every_members_file_over(self):
        bobs_file = _file(self.bob, "b.txt", self.group_docs)
        target = tree.create_folder(self.alice, "Inbox")

        tree.move(self.group_docs, target, acting_user=self.alice)

        bobs_file.refresh_from_db()
        self.assertIsNone(bobs_file.group_id)
        self.assertEqual(bobs_file.owner_id, self.alice.id)
        self.assertEqual(bobs_file.path, "Inbox/Docs/b.txt")


class MovingOntoAPathATreeHoldsTests(IsolatedMediaRootMixin, TestCase):
    """A move into another tree, to a path one of the two trees already holds.

    Only the moved subtree changes trees and buckets, not the rows already
    under that path. Each test gets its own media root: the folders land on
    the same storage paths from one test to the next, and a rollback leaves
    the blobs behind.
    """

    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.group = Group.objects.create(name="Team")
        self.alice.groups.add(self.group)
        self.bob.groups.add(self.group)
        self.group_root = tree.create_folder(self.alice, "Team", group=self.group)

    def _assert_in_tree(self, node, *, owner, group, path):
        node.refresh_from_db()
        self.assertEqual(
            (node.owner_id, node.group_id, node.path),
            (owner.id, group.id if group else None, path),
        )

    def test_a_group_folder_moved_out_leaves_the_groups_same_path_alone(self):
        group_docs = tree.create_folder(self.alice, "Docs", parent=self.group_root)
        theirs = _file(self.alice, "z.txt", group_docs)
        docs = tree.create_folder(
            self.alice,
            "Docs",
            parent=tree.create_folder(self.alice, "Drafts", parent=self.group_root),
        )
        moved = _file(self.alice, "w.txt", docs)
        bobs_team = tree.create_folder(self.bob, "Team")

        tree.move(docs, bobs_team, acting_user=self.bob)

        self._assert_in_tree(
            theirs, owner=self.alice, group=self.group, path="Team/Docs/z.txt"
        )
        self._assert_in_tree(moved, owner=self.bob, group=None, path="Team/Docs/w.txt")

    def test_a_group_folder_named_like_its_root_moved_to_ones_root_takes_only_itself(
        self,
    ):
        group_docs = tree.create_folder(self.alice, "Docs", parent=self.group_root)
        theirs = _file(self.alice, "z.txt", group_docs)
        namesake = tree.create_folder(self.alice, "Team", parent=group_docs)
        moved = _file(self.alice, "w.txt", namesake)

        tree.move(namesake, None, acting_user=self.bob)

        self._assert_in_tree(
            group_docs, owner=self.alice, group=self.group, path="Team/Docs"
        )
        self._assert_in_tree(
            theirs, owner=self.alice, group=self.group, path="Team/Docs/z.txt"
        )
        self._assert_in_tree(moved, owner=self.bob, group=None, path="Team/w.txt")

    def test_each_bucket_is_charged_for_the_moved_subtree_alone(self):
        personal_docs = tree.create_folder(
            self.alice, "Docs", parent=tree.create_folder(self.alice, "Team")
        )
        _file(self.alice, "x.txt", personal_docs, b"1234")
        docs = tree.create_folder(
            self.alice, "Docs", parent=tree.create_folder(self.alice, "Other")
        )
        _file(self.alice, "y.txt", docs, b"12")
        # Seeds both counters, so the move has rows to charge.
        bucket_usage.used_bytes(owner=self.alice, group=None)
        bucket_usage.used_bytes(owner=None, group=self.group)

        tree.move(docs, self.group_root, acting_user=self.alice)

        self.assertEqual(
            (
                bucket_usage.used_bytes(owner=self.alice, group=None),
                bucket_usage.used_bytes(owner=None, group=self.group),
            ),
            (4, 2),
        )

    def test_a_trashed_folder_at_the_destination_path_is_not_charged_again(self):
        trashed = tree.create_folder(self.bob, "Specs")
        _file(self.bob, "old.txt", trashed, b"1234")
        trash.soft_delete(trashed, acting_user=self.bob)
        specs = tree.create_folder(self.alice, "Specs", parent=self.group_root)
        _file(self.alice, "new.txt", specs, b"12")
        # Seeds the counter, trashed bytes included, so the move has a row
        # to charge.
        self.assertEqual(bucket_usage.used_bytes(owner=self.bob, group=None), 4)

        tree.move(specs, None, acting_user=self.bob)

        self.assertEqual(bucket_usage.used_bytes(owner=self.bob, group=None), 6)


class FoldersSharingAPathWithTheTrashTests(IsolatedMediaRootMixin, TestCase):
    """A trashed folder keeps its path, and only live names are unique.

    So a live folder and a trashed one can sit at the same path of one tree,
    and the subtree of either is the rows below it, never the other's.
    """

    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.group = Group.objects.create(name="Team")
        self.alice.groups.add(self.group)
        self.group_root = tree.create_folder(self.alice, "Team", group=self.group)

    def _trashed_docs(self, parent, name="Docs"):
        folder = tree.create_folder(self.alice, name, parent=parent)
        old = _file(self.alice, "old.txt", folder, b"1234")
        trash.soft_delete(folder, acting_user=self.alice)
        return folder, old

    def test_moving_a_folder_out_leaves_a_trashed_namesake_behind(self):
        trashed_docs, old = self._trashed_docs(self.group_root)
        docs = tree.create_folder(self.alice, "Docs", parent=self.group_root)
        new = _file(self.alice, "new.txt", docs, b"12")
        inbox = tree.create_folder(self.alice, "Inbox")

        tree.move(docs, inbox, acting_user=self.alice)

        old.refresh_from_db()
        self.assertEqual(
            (old.owner_id, old.group_id, old.path, old.parent_id),
            (self.alice.id, self.group.id, "Team/Docs/old.txt", trashed_docs.pk),
        )
        new.refresh_from_db()
        self.assertEqual((new.group_id, new.path), (None, "Inbox/Docs/new.txt"))

    def test_renaming_a_folder_leaves_a_trashed_namesake_in_its_path(self):
        _, old = self._trashed_docs(None)
        docs = tree.create_folder(self.alice, "Docs")

        tree.rename(docs, "Papers", acting_user=self.alice)

        old.refresh_from_db()
        self.assertEqual(old.path, "Docs/old.txt")

    def test_renaming_a_folder_leaves_a_trashed_namesake_in_another_case_alone(self):
        _, old = self._trashed_docs(None, name="docs")
        docs = tree.create_folder(self.alice, "Docs")

        tree.rename(docs, "Papers", acting_user=self.alice)

        old.refresh_from_db()
        self.assertEqual(old.path, "docs/old.txt")

    def test_a_folder_restored_under_a_new_name_leaves_the_live_namesake_alone(self):
        trashed_docs, old = self._trashed_docs(None)
        docs = tree.create_folder(self.alice, "Docs")
        new = _file(self.alice, "new.txt", docs, b"12")

        trash.restore(trashed_docs, acting_user=self.alice)

        trashed_docs.refresh_from_db()
        self.assertNotEqual(trashed_docs.name, "Docs")
        old.refresh_from_db()
        self.assertEqual(
            (old.deleted_at, old.path), (None, f"{trashed_docs.name}/old.txt")
        )
        new.refresh_from_db()
        self.assertEqual(new.path, "Docs/new.txt")

    def test_subtree_bytes_leaves_a_trashed_namesake_out(self):
        trashed_docs, _ = self._trashed_docs(None)
        docs = tree.create_folder(self.alice, "Docs")
        _file(self.alice, "new.txt", docs, b"12")

        self.assertEqual(
            (
                subtree_bytes(docs, include_trashed=True),
                subtree_bytes(trashed_docs, include_trashed=True),
            ),
            (2, 4),
        )


class SubtreeReadsTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.group = Group.objects.create(name="Team")
        self.alice.groups.add(self.group)
        self.bob.groups.add(self.group)
        group_root = tree.create_folder(self.alice, "Team", group=self.group)
        self.group_docs = tree.create_folder(self.alice, "Docs", parent=group_root)
        self.bobs_group_file = _file(self.bob, "b.txt", self.group_docs)
        personal_docs = tree.create_folder(
            self.alice, "Docs", parent=tree.create_folder(self.alice, "Team")
        )
        self.personal_file = _file(self.alice, "x.txt", personal_docs)
        self.bob_docs = tree.create_folder(self.bob, "Docs")
        self.client.force_authenticate(self.alice)

    def test_bulk_download_of_a_group_folder_zips_that_folder_only(self):
        response = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.group_docs.uuid)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        archive = io.BytesIO(b"".join(response.streaming_content))
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(zf.namelist(), ["Docs/b.txt"])

    def test_descendants_of_another_users_folder_list_none_of_mine(self):
        alices_docs = tree.create_folder(self.alice, "Docs")
        _file(self.alice, "mine.txt", alices_docs)

        response = self.client.get(
            "/api/v1/files",
            {"ancestor": str(self.bob_docs.uuid)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])
