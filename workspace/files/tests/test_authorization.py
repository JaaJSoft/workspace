from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from workspace.files.models import File, FileShare
from workspace.files.queries import (
    FilePermission,
    accessible_file_ids,
    accessible_files_q,
    can_access,
    can_create_in,
    get_permission,
    tree_files_qs,
    user_files_qs,
    user_group_files_qs,
)

User = get_user_model()


class FileAuthzMixin:
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass")
        self.bob = User.objects.create_user(username="bob", password="pass")
        self.group = Group.objects.create(name="Engineering")
        self.alice.groups.add(self.group)

    def _make_file(self, owner, name="test.txt", parent=None, group=None):
        return File.objects.create(
            owner=owner,
            name=name,
            node_type=File.NodeType.FILE,
            parent=parent,
            group=group,
        )

    def _make_folder(self, owner, name="folder", parent=None, group=None):
        return File.objects.create(
            owner=owner,
            name=name,
            node_type=File.NodeType.FOLDER,
            parent=parent,
            group=group,
        )


# ── accessible_files_q ─────────────────────────────────────────


class AccessibleFilesQTests(FileAuthzMixin, TestCase):
    def test_includes_owned_files(self):
        f = self._make_file(self.alice)
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertIn(f, list(qs))

    def test_excludes_other_users_files(self):
        f = self._make_file(self.bob)
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertNotIn(f, list(qs))

    def test_includes_group_files(self):
        f = self._make_file(self.bob, group=self.group)
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertIn(f, list(qs))

    def test_excludes_group_files_when_not_member(self):
        f = self._make_file(self.alice, group=self.group)
        qs = File.objects.filter(accessible_files_q(self.bob))
        # Bob is not in the group, but alice owns it - bob should not see it
        # unless it's shared. Bob is not the owner either.
        self.assertNotIn(f, list(qs))

    def test_includes_shared_files(self):
        f = self._make_file(self.bob)
        FileShare.objects.create(
            file=f,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="ro",
        )
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertIn(f, list(qs))

    def test_includes_deleted_files_owned(self):
        """accessible_files_q does NOT filter deleted_at per docstring."""
        f = self._make_file(self.alice)
        f.deleted_at = timezone.now()
        f.save()
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertIn(f, list(qs))

    def test_no_duplicates_when_owned_and_shared(self):
        f = self._make_file(self.alice)
        FileShare.objects.create(
            file=f,
            shared_by=self.alice,
            shared_with=self.alice,
            permission="rw",
        )
        qs = File.objects.filter(accessible_files_q(self.alice))
        self.assertEqual(qs.distinct().count(), 1)


# ── accessible_file_ids ────────────────────────────────────────


class AccessibleFileIdsTests(FileAuthzMixin, TestCase):
    """accessible_file_ids must stay equivalent to accessible_files_q.

    It is the UNION-based twin used on hot paths (activity feed); any
    divergence between the two means a permission leak or a hole in one
    of them.
    """

    def _q_ids(self, user):
        return set(
            File.objects.filter(accessible_files_q(user)).values_list("pk", flat=True)
        )

    def _union_ids(self, user):
        return set(accessible_file_ids(user))

    def test_includes_owned_files(self):
        f = self._make_file(self.alice)
        self.assertIn(f.pk, self._union_ids(self.alice))

    def test_excludes_other_users_files(self):
        f = self._make_file(self.bob)
        self.assertNotIn(f.pk, self._union_ids(self.alice))

    def test_includes_group_files(self):
        f = self._make_file(self.bob, group=self.group)
        self.assertIn(f.pk, self._union_ids(self.alice))

    def test_includes_shared_files(self):
        f = self._make_file(self.bob)
        FileShare.objects.create(
            file=f,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="ro",
        )
        self.assertIn(f.pk, self._union_ids(self.alice))

    def test_includes_deleted_files_owned(self):
        """Like accessible_files_q, deleted_at is NOT filtered."""
        f = self._make_file(self.alice)
        f.deleted_at = timezone.now()
        f.save()
        self.assertIn(f.pk, self._union_ids(self.alice))

    def test_usable_as_in_subquery(self):
        f = self._make_file(self.alice)
        qs = File.objects.filter(pk__in=accessible_file_ids(self.alice))
        self.assertIn(f, list(qs))

    def test_equivalent_to_accessible_files_q(self):
        """Full-scenario equivalence: owned + group + shared + deleted + foreign."""
        self._make_file(self.alice, name="owned.txt")
        self._make_file(self.bob, name="group.txt", group=self.group)
        shared = self._make_file(self.bob, name="shared.txt")
        FileShare.objects.create(
            file=shared,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="ro",
        )
        trashed = self._make_file(self.alice, name="trashed.txt")
        trashed.deleted_at = timezone.now()
        trashed.save()
        self._make_file(self.bob, name="foreign.txt")

        for user in (self.alice, self.bob):
            self.assertEqual(self._union_ids(user), self._q_ids(user))

    def test_include_deleted_false_excludes_trashed_on_every_branch(self):
        """One live and one trashed file per access branch (owned/group/shared)."""
        # Group files sit under a folder: only one root node per group is
        # allowed (unique_group_root_folder).
        group_root = self._make_folder(self.bob, name="group-root", group=self.group)
        live_owned = self._make_file(self.alice, name="live-owned.txt")
        live_group = self._make_file(
            self.bob, name="live-group.txt", group=self.group, parent=group_root
        )
        live_shared = self._make_file(self.bob, name="live-shared.txt")
        trashed_owned = self._make_file(self.alice, name="dead-owned.txt")
        trashed_group = self._make_file(
            self.bob, name="dead-group.txt", group=self.group, parent=group_root
        )
        trashed_shared = self._make_file(self.bob, name="dead-shared.txt")
        for f in (live_shared, trashed_shared):
            FileShare.objects.create(
                file=f,
                shared_by=self.bob,
                shared_with=self.alice,
                permission="ro",
            )
        for f in (trashed_owned, trashed_group, trashed_shared):
            f.deleted_at = timezone.now()
            f.save()

        live_ids = set(accessible_file_ids(self.alice, include_deleted=False))
        self.assertEqual(
            live_ids,
            {group_root.pk, live_owned.pk, live_group.pk, live_shared.pk},
        )
        # And it must stay equivalent to the Q form + deleted_at filter.
        self.assertEqual(
            live_ids,
            set(
                File.objects.filter(
                    accessible_files_q(self.alice),
                    deleted_at__isnull=True,
                ).values_list("pk", flat=True)
            ),
        )


# ── user_files_qs ──────────────────────────────────────────────


class UserFilesQsTests(FileAuthzMixin, TestCase):
    def test_includes_owned_personal_files(self):
        f = self._make_file(self.alice)
        qs = user_files_qs(self.alice)
        self.assertIn(f, list(qs))

    def test_excludes_group_files(self):
        f = self._make_file(self.alice, group=self.group)
        qs = user_files_qs(self.alice)
        self.assertNotIn(f, list(qs))

    def test_excludes_deleted_files(self):
        f = self._make_file(self.alice)
        f.deleted_at = timezone.now()
        f.save()
        qs = user_files_qs(self.alice)
        self.assertNotIn(f, list(qs))

    def test_excludes_other_users_files(self):
        self._make_file(self.bob)
        qs = user_files_qs(self.alice)
        self.assertEqual(qs.count(), 0)


# ── user_group_files_qs ────────────────────────────────────────


class UserGroupFilesQsTests(FileAuthzMixin, TestCase):
    def test_includes_group_files_for_member(self):
        f = self._make_file(self.bob, group=self.group)
        qs = user_group_files_qs(self.alice)
        self.assertIn(f, list(qs))

    def test_excludes_files_from_non_member_groups(self):
        other_group = Group.objects.create(name="Design")
        f = self._make_file(self.bob, group=other_group)
        qs = user_group_files_qs(self.alice)
        self.assertNotIn(f, list(qs))

    def test_excludes_deleted_group_files(self):
        f = self._make_file(self.bob, group=self.group)
        f.deleted_at = timezone.now()
        f.save()
        qs = user_group_files_qs(self.alice)
        self.assertNotIn(f, list(qs))

    def test_excludes_personal_files(self):
        self._make_file(self.alice)
        qs = user_group_files_qs(self.alice)
        self.assertEqual(qs.count(), 0)


class TreeFilesQsTests(FileAuthzMixin, TestCase):
    def test_personal_and_group_nodes_whoever_made_them(self):
        mine = self._make_file(self.alice)
        theirs_in_group = self._make_file(self.bob, group=self.group)
        self.assertEqual(set(tree_files_qs(self.alice)), {mine, theirs_in_group})

    def test_leaves_out_other_trees_shares_and_the_trash(self):
        self._make_file(self.bob)
        self._make_file(self.bob, group=Group.objects.create(name="Design"))
        shared = self._make_file(self.bob, name="shared.txt")
        FileShare.objects.create(
            file=shared, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )
        trashed = self._make_file(self.alice, name="trashed.txt")
        trashed.deleted_at = timezone.now()
        trashed.save()
        self.assertFalse(tree_files_qs(self.alice).exists())

    def test_a_former_member_loses_the_nodes_they_made_in_the_group(self):
        made = self._make_file(self.alice, group=self.group)
        self.alice.groups.remove(self.group)
        self.assertNotIn(made, tree_files_qs(self.alice))


# ── get_permission ──────────────────────────────────────────────


class GetPermissionTests(FileAuthzMixin, TestCase):
    def test_owner_gets_manage(self):
        f = self._make_file(self.alice)
        self.assertEqual(get_permission(self.alice, f), FilePermission.MANAGE)

    def test_group_member_gets_edit(self):
        f = self._make_file(self.bob, group=self.group)
        self.assertEqual(get_permission(self.alice, f), FilePermission.EDIT)

    def test_shared_rw_gets_write(self):
        f = self._make_file(self.bob)
        FileShare.objects.create(
            file=f,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="rw",
        )
        self.assertEqual(get_permission(self.alice, f), FilePermission.WRITE)

    def test_shared_ro_gets_view(self):
        f = self._make_file(self.bob)
        FileShare.objects.create(
            file=f,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="ro",
        )
        self.assertEqual(get_permission(self.alice, f), FilePermission.VIEW)

    def test_no_relation_returns_none(self):
        f = self._make_file(self.bob)
        self.assertIsNone(get_permission(self.alice, f))

    def test_deleted_file_returns_none_for_non_owner(self):
        f = self._make_file(self.bob, group=self.group)
        f.deleted_at = timezone.now()
        f.save()
        self.assertIsNone(get_permission(self.alice, f))

    def test_owner_still_sees_deleted_files(self):
        f = self._make_file(self.alice)
        f.deleted_at = timezone.now()
        f.save()
        self.assertEqual(get_permission(self.alice, f), FilePermission.MANAGE)

    def test_permission_ordering(self):
        """Permissions should be comparable: MANAGE > EDIT > WRITE > VIEW."""
        self.assertGreater(FilePermission.MANAGE, FilePermission.EDIT)
        self.assertGreater(FilePermission.EDIT, FilePermission.WRITE)
        self.assertGreater(FilePermission.WRITE, FilePermission.VIEW)


# ── can_access ──────────────────────────────────────────────────


class CanAccessTests(FileAuthzMixin, TestCase):
    def test_owner_can_access(self):
        f = self._make_file(self.alice)
        self.assertTrue(can_access(self.alice, f))

    def test_group_member_can_access(self):
        f = self._make_file(self.bob, group=self.group)
        self.assertTrue(can_access(self.alice, f))

    def test_shared_user_can_access(self):
        f = self._make_file(self.bob)
        FileShare.objects.create(
            file=f,
            shared_by=self.bob,
            shared_with=self.alice,
            permission="ro",
        )
        self.assertTrue(can_access(self.alice, f))

    def test_unrelated_user_cannot_access(self):
        f = self._make_file(self.bob)
        self.assertFalse(can_access(self.alice, f))

    def test_deleted_file_not_accessible_to_non_owner(self):
        f = self._make_file(self.bob, group=self.group)
        f.deleted_at = timezone.now()
        f.save()
        self.assertFalse(can_access(self.alice, f))


# ── can_create_in ──────────────────────────────────────────────


class CanCreateInTests(FileAuthzMixin, TestCase):
    def test_owner_can_create_in_own_folder(self):
        folder = self._make_folder(self.alice)
        self.assertTrue(can_create_in(self.alice, folder))

    def test_group_member_can_create_in_group_folder(self):
        folder = self._make_folder(self.bob, group=self.group)
        self.assertTrue(can_create_in(self.alice, folder))

    def test_unrelated_user_cannot_create(self):
        folder = self._make_folder(self.bob)
        self.assertFalse(can_create_in(self.alice, folder))

    def test_read_write_share_cannot_create(self):
        folder = self._make_folder(self.bob)
        FileShare.objects.create(
            file=folder, shared_by=self.bob, shared_with=self.alice, permission="rw"
        )
        self.assertFalse(can_create_in(self.alice, folder))

    def test_owner_cannot_create_in_trashed_folder(self):
        folder = self._make_folder(self.alice)
        folder.deleted_at = timezone.now()
        folder.save()
        self.assertFalse(can_create_in(self.alice, folder))

    def test_owner_cannot_create_under_a_file(self):
        f = self._make_file(self.alice)
        self.assertFalse(can_create_in(self.alice, f))
