"""Sharing a file with an ``auth.Group``.

A group share is resolved at read time through the viewer's group
membership: joining the group grants access, leaving it revokes it, and no
row is written on either transition.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.core.events import emit
from workspace.core.tests.streams import OpenStream
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.events import FileUpdated
from workspace.files.models import File, FileEvent, FileShare
from workspace.files.queries import (
    FilePermission,
    accessible_file_ids,
    accessible_files_q,
    get_permission,
    get_permissions_bulk,
)
from workspace.files.services import trash, tree
from workspace.files.services.comments import mentionable_users
from workspace.files.services.sharing import share_file, unshare_file
from workspace.files.sse_provider import SLUG
from workspace.files.tests.operations import outcome_of, run_operation
from workspace.notifications.models import Notification
from workspace.users.models import GroupVisibility

User = get_user_model()


class GroupShareFixtures:
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.member = User.objects.create_user(username="member", password="pw")
        self.outsider = User.objects.create_user(username="outsider", password="pw")
        self.team = Group.objects.create(name="Team")
        self.member.groups.add(self.team)
        self.file = tree.create_file(
            self.owner, "doc.txt", content=ContentFile(b"hello"), mime_type="text/plain"
        )

    def _share_with_team(self, permission="ro"):
        return FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with_group=self.team,
            permission=permission,
        )


class FileShareTargetConstraintTests(GroupShareFixtures, TestCase):
    def test_group_share_row(self):
        share = self._share_with_team()
        self.assertIsNone(share.shared_with)
        self.assertEqual(share.shared_with_group, self.team)

    def test_exactly_one_target_both_set_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            FileShare.objects.create(
                file=self.file,
                shared_by=self.owner,
                shared_with=self.member,
                shared_with_group=self.team,
            )

    def test_exactly_one_target_none_set_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            FileShare.objects.create(file=self.file, shared_by=self.owner)

    def test_one_share_per_file_and_group(self):
        self._share_with_team()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._share_with_team()

    def test_one_share_per_file_and_user_still_enforced(self):
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.member
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            FileShare.objects.create(
                file=self.file, shared_by=self.owner, shared_with=self.member
            )

    def test_a_user_share_and_a_group_share_coexist_on_one_file(self):
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.member
        )
        self._share_with_team()
        self.assertEqual(FileShare.objects.filter(file=self.file).count(), 2)

    def test_deleting_the_group_removes_the_share(self):
        self._share_with_team()
        self.team.delete()
        self.assertEqual(FileShare.objects.count(), 0)

    def test_reaching_selects_user_and_group_shares(self):
        direct = FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.outsider
        )
        via_group = self._share_with_team()
        self.assertEqual(set(FileShare.objects.reaching(self.member)), {via_group})
        self.assertEqual(set(FileShare.objects.reaching(self.outsider)), {direct})
        self.assertEqual(set(FileShare.objects.reaching(self.owner)), set())


class GroupSharePermissionTests(GroupShareFixtures, TestCase):
    def test_ro_group_share_grants_view_to_members(self):
        self._share_with_team("ro")
        self.assertEqual(get_permission(self.member, self.file), FilePermission.VIEW)

    def test_rw_group_share_grants_write_to_members(self):
        self._share_with_team("rw")
        self.assertEqual(get_permission(self.member, self.file), FilePermission.WRITE)

    def test_non_member_gets_nothing(self):
        self._share_with_team("rw")
        self.assertIsNone(get_permission(self.outsider, self.file))

    def test_leaving_the_group_revokes_access(self):
        self._share_with_team("rw")
        self.member.groups.remove(self.team)
        self.assertIsNone(get_permission(self.member, self.file))

    def test_joining_the_group_grants_access(self):
        self._share_with_team("rw")
        self.outsider.groups.add(self.team)
        self.assertEqual(
            get_permission(self.outsider, self.file),
            FilePermission.WRITE,
        )

    def test_highest_permission_wins_across_user_and_group_shares(self):
        self._share_with_team("ro")
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.member,
            permission="rw",
        )
        self.assertEqual(get_permission(self.member, self.file), FilePermission.WRITE)

    def test_trashed_file_is_not_reachable_through_a_group_share(self):
        self._share_with_team("rw")
        trash.soft_delete(self.file, acting_user=self.owner)
        self.file.refresh_from_db()
        self.assertIsNone(get_permission(self.member, self.file))

    def test_bulk_resolution_mixes_targets_in_one_pass(self):
        other = File.objects.create(
            owner=self.owner, name="other.txt", node_type=File.NodeType.FILE
        )
        self._share_with_team("ro")
        FileShare.objects.create(
            file=other, shared_by=self.owner, shared_with=self.member, permission="rw"
        )
        perms = get_permissions_bulk(self.member, [self.file, other])
        self.assertEqual(perms[self.file.pk], FilePermission.VIEW)
        self.assertEqual(perms[other.pk], FilePermission.WRITE)


class GroupShareAccessQuerysetTests(GroupShareFixtures, TestCase):
    def test_accessible_files_q_includes_group_shared_file(self):
        self._share_with_team()
        qs = File.objects.filter(accessible_files_q(self.member))
        self.assertIn(self.file, qs)
        qs = File.objects.filter(accessible_files_q(self.outsider))
        self.assertNotIn(self.file, qs)

    def test_accessible_file_ids_includes_group_shared_file(self):
        self._share_with_team()
        self.assertIn(self.file.pk, set(accessible_file_ids(self.member)))
        self.assertNotIn(self.file.pk, set(accessible_file_ids(self.outsider)))

    def test_no_duplicates_when_shared_with_user_and_group(self):
        self._share_with_team()
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.member
        )
        qs = File.objects.filter(accessible_files_q(self.member))
        self.assertEqual(qs.distinct().count(), 1)
        self.assertEqual(len(list(accessible_file_ids(self.member))), 1)


class GroupShareServiceTests(GroupShareFixtures, TestCase):
    def test_share_file_records_group_in_event(self):
        share, created, changed = share_file(
            self.file,
            target_group=self.team,
            permission="rw",
            acting_user=self.owner,
        )
        self.assertTrue(created)
        self.assertFalse(changed)
        self.assertEqual(share.shared_with_group, self.team)
        ev = FileEvent.objects.get(file=self.file, action=FileEvent.Action.SHARED)
        self.assertEqual(ev.metadata["shared_with_group_id"], self.team.pk)
        self.assertEqual(ev.metadata["shared_with_group_name"], "Team")
        self.assertEqual(ev.metadata["permission"], "rw")
        self.assertNotIn("shared_with_id", ev.metadata)

    def test_share_file_updates_group_permission(self):
        share_file(
            self.file, target_group=self.team, permission="ro", acting_user=self.owner
        )
        share, created, changed = share_file(
            self.file, target_group=self.team, permission="rw", acting_user=self.owner
        )
        self.assertFalse(created)
        self.assertTrue(changed)
        self.assertEqual(share.permission, "rw")
        ev = FileEvent.objects.get(
            file=self.file, action=FileEvent.Action.SHARE_PERMISSION_CHANGED
        )
        self.assertEqual(ev.metadata["shared_with_group_name"], "Team")
        self.assertEqual(ev.metadata["old_permission"], "ro")
        self.assertEqual(ev.metadata["new_permission"], "rw")

    def test_unshare_file_group(self):
        self._share_with_team()
        self.assertEqual(
            unshare_file(self.file, target_group=self.team, acting_user=self.owner), 1
        )
        self.assertEqual(FileShare.objects.count(), 0)
        ev = FileEvent.objects.get(file=self.file, action=FileEvent.Action.UNSHARED)
        self.assertEqual(ev.metadata["shared_with_group_name"], "Team")

    def test_unshare_group_leaves_user_share_alone(self):
        self._share_with_team()
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.member
        )
        unshare_file(self.file, target_group=self.team, acting_user=self.owner)
        self.assertEqual(FileShare.objects.filter(shared_with=self.member).count(), 1)

    def test_exactly_one_target_required(self):
        with self.assertRaises(ValueError):
            share_file(self.file, permission="ro", acting_user=self.owner)
        with self.assertRaises(ValueError):
            share_file(
                self.file,
                target_user=self.member,
                target_group=self.team,
                permission="ro",
                acting_user=self.owner,
            )


class GroupShareAPITests(GroupShareFixtures, APITestCase):
    def setUp(self):
        super().setUp()
        self.url = f"/api/v1/files/{self.file.uuid}/shares"
        self.client.force_authenticate(user=self.owner)

    def tearDown(self):
        cache.clear()

    def test_share_with_group(self):
        resp = self.client.post(
            self.url, {"group": self.team.pk, "permission": "rw"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        share = FileShare.objects.get(file=self.file)
        self.assertEqual(resp.data["uuid"], str(share.pk))
        self.assertEqual(resp.data["group"], {"id": self.team.pk, "name": "Team"})
        self.assertIsNone(resp.data["user"])
        self.assertIsNone(resp.data["project"])
        self.assertEqual(resp.data["permission"], "rw")
        self.assertEqual(share.shared_with_group, self.team)
        self.assertIsNone(share.shared_with)

    def test_share_with_group_default_ro(self):
        resp = self.client.post(self.url, {"group": self.team.pk}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(FileShare.objects.get(file=self.file).permission, "ro")

    def test_share_with_group_updates_permission(self):
        share = self._share_with_team("ro")
        resp = self.client.patch(
            f"/api/v1/files/shares/{share.uuid}", {"permission": "rw"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["group"]["id"], self.team.pk)
        self.assertEqual(FileShare.objects.get(file=self.file).permission, "rw")

    def test_sharing_twice_with_the_group_is_refused(self):
        self._share_with_team("ro")
        resp = self.client.post(
            self.url, {"group": self.team.pk, "permission": "rw"}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("group", resp.data)
        self.assertEqual(FileShare.objects.get(file=self.file).permission, "ro")

    def test_the_target_of_a_share_cannot_be_changed(self):
        share = self._share_with_team("ro")
        resp = self.client.patch(
            f"/api/v1/files/shares/{share.uuid}",
            {"user": self.outsider.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        share.refresh_from_db()
        self.assertEqual(share.shared_with_group, self.team)
        self.assertIsNone(share.shared_with)

    def test_share_with_group_the_sharer_is_not_in(self):
        self.assertFalse(self.owner.groups.filter(pk=self.team.pk).exists())
        resp = self.client.post(self.url, {"group": self.team.pk}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_share_with_unknown_group(self):
        resp = self.client.post(self.url, {"group": 999999}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("group", resp.data)

    def test_share_with_malformed_group(self):
        resp = self.client.post(self.url, {"group": "abc"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_share_requires_exactly_one_target(self):
        resp = self.client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        resp = self.client.post(
            self.url,
            {"user": self.member.pk, "group": self.team.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(FileShare.objects.exists())

    def test_share_folder_with_group_rejected(self):
        folder = File.objects.create(
            owner=self.owner, name="Docs", node_type=File.NodeType.FOLDER
        )
        resp = self.client.post(
            f"/api/v1/files/{folder.uuid}/shares",
            {"group": self.team.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_share_with_group_notifies_members_but_not_the_sharer(self):
        self.owner.groups.add(self.team)
        resp = self.client.post(self.url, {"group": self.team.pk}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        recipients = set(
            Notification.objects.filter(origin="files").values_list(
                "recipient_id", flat=True
            )
        )
        self.assertEqual(recipients, {self.member.pk})

    def test_unshare_group(self):
        share = self._share_with_team()
        resp = self.client.delete(f"/api/v1/files/shares/{share.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(FileShare.objects.count(), 0)

    def test_shares_list_names_the_target_of_each_share(self):
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.outsider,
            permission="rw",
        )
        self._share_with_team("ro")
        resp = self.client.get(f"/api/v1/files/{self.file.uuid}/shares")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        to_user, to_group = resp.data
        self.assertEqual(to_user["user"]["id"], self.outsider.pk)
        self.assertEqual(to_user["user"]["username"], "outsider")
        self.assertIsNone(to_user["group"])
        self.assertEqual(to_user["permission"], "rw")
        self.assertEqual(to_group["group"], {"id": self.team.pk, "name": "Team"})
        self.assertIsNone(to_group["user"])
        self.assertEqual(to_group["permission"], "ro")
        self.assertTrue(to_group["created_at"].endswith("Z"))

    def test_shared_with_me_lists_group_shared_file(self):
        self._share_with_team()
        self.client.force_authenticate(user=self.member)
        resp = self.client.get("/api/v1/files?scope=shared")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([f["uuid"] for f in resp.data], [str(self.file.uuid)])

    def test_shared_with_me_lists_a_doubly_shared_file_once(self):
        self._share_with_team()
        FileShare.objects.create(
            file=self.file, shared_by=self.owner, shared_with=self.member
        )
        self.client.force_authenticate(user=self.member)
        resp = self.client.get("/api/v1/files?scope=shared")
        self.assertEqual(len(resp.data), 1)

    def test_shared_with_me_empty_for_non_member(self):
        self._share_with_team()
        self.client.force_authenticate(user=self.outsider)
        resp = self.client.get("/api/v1/files?scope=shared")
        self.assertEqual(resp.data, [])

    def test_member_can_read_content_and_outsider_cannot(self):
        self._share_with_team()
        url = f"/api/v1/files/{self.file.uuid}/content"
        self.client.force_authenticate(user=self.member)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_200_OK)
        self.client.force_authenticate(user=self.outsider)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_404_NOT_FOUND)

    def test_rw_member_can_write_content_ro_member_cannot(self):
        self._share_with_team("ro")
        url = f"/api/v1/files/{self.file.uuid}/content"
        self.client.force_authenticate(user=self.member)

        def upload():
            return self.client.put(url, data=b"changed", content_type="text/plain")

        self.assertEqual(upload().status_code, status.HTTP_403_FORBIDDEN)
        FileShare.objects.filter(file=self.file).update(permission="rw")
        self.assertEqual(upload().status_code, status.HTTP_200_OK)

    def test_deleting_the_file_notifies_group_members(self):
        self._share_with_team()
        resp = run_operation(self.client, "trash", [self.file])
        self.assertEqual(outcome_of(resp), ({"done": 1}, []))
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.member, title__contains="deleted"
            ).exists()
        )


class GroupShareUITests(GroupShareFixtures, TestCase):
    def test_shared_view_lists_group_shared_file(self):
        self._share_with_team()
        self.client.force_login(self.member)
        resp = self.client.get("/files?shared=1")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "doc.txt")

    def test_properties_panel_lists_group_share(self):
        self._share_with_team("rw")
        self.client.force_login(self.owner)
        resp = self.client.get(
            reverse("files_ui:properties", kwargs={"uuid": self.file.uuid})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Team")


class GroupShareFanOutTests(GroupShareFixtures, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_sse_event_reaches_group_members(self):
        self._share_with_team()
        member_stream = OpenStream(self.member, SLUG)
        outsider_stream = OpenStream(self.outsider, SLUG)
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            emit(FileUpdated, self.file, actor=self.owner)
        self.assertEqual(len(member_stream.wake()), 1)
        self.assertEqual(outsider_stream.wake(), [])

    def test_group_members_are_mentionable(self):
        self._share_with_team()
        self.assertEqual(
            {u.pk for u in mentionable_users(self.file)},
            {self.owner.pk, self.member.pk},
        )

    def test_inactive_group_member_is_not_mentionable(self):
        self._share_with_team()
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        self.assertEqual({u.pk for u in mentionable_users(self.file)}, {self.owner.pk})


class HiddenGroupShareAPITests(GroupShareFixtures, APITestCase):
    """A hidden group the sharer is not in answers like a group that does
    not exist, so the share endpoint cannot be used to probe for it."""

    def setUp(self):
        super().setUp()
        self.url = f"/api/v1/files/{self.file.uuid}/shares"
        GroupVisibility.objects.create(group=self.team, is_hidden=True)
        gone = Group.objects.create(name="Gone")
        self.missing_id = gone.pk
        gone.delete()
        self.client.force_authenticate(user=self.owner)

    def tearDown(self):
        cache.clear()

    def _answer(self, group_id):
        resp = self.client.post(self.url, {"group": group_id}, format="json")
        # The refusal quotes the id it was sent, the one thing that may differ.
        return resp.status_code, resp.content.replace(str(group_id).encode(), b"<id>")

    def test_sharing_with_it_answers_like_a_missing_group(self):
        hidden = self._answer(self.team.pk)
        self.assertEqual(hidden[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(hidden, self._answer(self.missing_id))
        self.assertFalse(FileShare.objects.exists())

    def test_a_member_shares_with_it(self):
        self.owner.groups.add(self.team)
        resp = self.client.post(self.url, {"group": self.team.pk}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_a_share_made_before_leaving_it_can_still_be_removed(self):
        share = self._share_with_team()
        resp = self.client.delete(f"/api/v1/files/shares/{share.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(FileShare.objects.exists())
