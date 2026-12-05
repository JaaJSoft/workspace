"""Sharing a file with a project.

A project share is resolved at read time through project access
(``user_project_ids``): individual members and members of the attached
groups can open the file, joining or leaving the project needs no row
change.
"""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.test import TestCase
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
)
from workspace.files.services import tree
from workspace.files.services.comments import mentionable_users
from workspace.files.services.sharing import share_file, unshare_file
from workspace.files.sse_provider import SLUG
from workspace.notifications.models import Notification
from workspace.projects.services.members import add_member, remove_member
from workspace.projects.services.projects import create_project

User = get_user_model()


class ProjectShareFixtures:
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pw")
        self.member = User.objects.create_user(username="member", password="pw")
        self.grouped = User.objects.create_user(username="grouped", password="pw")
        self.outsider = User.objects.create_user(username="outsider", password="pw")
        self.project = create_project(self.owner, name="Website")
        self.membership = add_member(self.project, self.member)
        self.team = Group.objects.create(name="Team")
        self.grouped.groups.add(self.team)
        self.project.groups.add(self.team)
        self.file = tree.create_file(
            self.owner, "doc.txt", content=ContentFile(b"hello"), mime_type="text/plain"
        )

    def _share_with_project(self, permission="ro"):
        return FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with_project=self.project,
            permission=permission,
        )


class ProjectShareConstraintTests(ProjectShareFixtures, TestCase):
    def test_project_share_row(self):
        share = self._share_with_project()
        self.assertIsNone(share.shared_with)
        self.assertIsNone(share.shared_with_group)
        self.assertEqual(share.target, self.project)

    def test_project_and_user_together_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            FileShare.objects.create(
                file=self.file,
                shared_by=self.owner,
                shared_with=self.member,
                shared_with_project=self.project,
            )

    def test_one_share_per_file_and_project(self):
        self._share_with_project()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._share_with_project()

    def test_deleting_the_project_drops_the_share(self):
        self._share_with_project()
        self.project.delete()
        self.assertFalse(FileShare.objects.exists())


class ProjectSharePermissionTests(ProjectShareFixtures, TestCase):
    def test_member_gets_view_through_the_project(self):
        self._share_with_project()
        self.assertEqual(get_permission(self.member, self.file), FilePermission.VIEW)

    def test_group_member_gets_write_through_the_project(self):
        self._share_with_project("rw")
        self.assertEqual(get_permission(self.grouped, self.file), FilePermission.WRITE)

    def test_outsider_gets_nothing(self):
        self._share_with_project("rw")
        self.assertIsNone(get_permission(self.outsider, self.file))

    def test_leaving_the_project_revokes_access(self):
        self._share_with_project()
        remove_member(self.membership)
        self.assertIsNone(get_permission(self.member, self.file))

    def test_accessible_files_include_the_project_share(self):
        self._share_with_project()
        accessible = File.objects.filter(accessible_files_q(self.member))
        self.assertIn(self.file, accessible)
        ids = set(accessible_file_ids(self.member))
        self.assertIn(self.file.pk, ids)
        self.assertNotIn(
            self.file,
            File.objects.filter(accessible_files_q(self.outsider)),
        )


class ProjectShareServiceTests(ProjectShareFixtures, TestCase):
    def test_share_file_creates_the_row_and_the_event(self):
        share, created, changed = share_file(
            self.file,
            target_project=self.project,
            permission="rw",
            acting_user=self.owner,
        )
        self.assertTrue(created)
        self.assertFalse(changed)
        self.assertEqual(share.shared_with_project, self.project)
        event = FileEvent.objects.get(file=self.file, action=FileEvent.Action.SHARED)
        self.assertEqual(event.metadata["shared_with_project_name"], "Website")
        self.assertEqual(event.metadata["shared_with_project_id"], str(self.project.pk))

    def test_share_file_updates_the_permission(self):
        share_file(
            self.file,
            target_project=self.project,
            permission="ro",
            acting_user=self.owner,
        )
        _, created, changed = share_file(
            self.file,
            target_project=self.project,
            permission="rw",
            acting_user=self.owner,
        )
        self.assertFalse(created)
        self.assertTrue(changed)
        self.assertEqual(
            FileShare.objects.get(shared_with_project=self.project).permission, "rw"
        )

    def test_unshare_file_removes_the_row(self):
        self._share_with_project()
        deleted = unshare_file(
            self.file, target_project=self.project, acting_user=self.owner
        )
        self.assertEqual(deleted, 1)
        self.assertFalse(FileShare.objects.exists())
        self.assertTrue(
            FileEvent.objects.filter(
                file=self.file, action=FileEvent.Action.UNSHARED
            ).exists()
        )

    def test_two_targets_rejected(self):
        with self.assertRaises(ValueError):
            share_file(
                self.file,
                target_group=self.team,
                target_project=self.project,
                permission="ro",
                acting_user=self.owner,
            )


class ProjectShareAPITests(ProjectShareFixtures, APITestCase):
    def setUp(self):
        super().setUp()
        self.url = f"/api/v1/files/{self.file.uuid}/shares"

    def test_owner_shares_with_a_project_they_can_open(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.post(
            self.url, {"project": str(self.project.uuid), "permission": "rw"}
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        share = FileShare.objects.get()
        self.assertEqual(share.shared_with_project, self.project)
        self.assertEqual(share.permission, "rw")
        self.assertEqual(resp.data["project"]["uuid"], str(self.project.uuid))
        self.assertEqual(resp.data["project"]["name"], "Website")
        self.assertIsNone(resp.data["user"])
        self.assertIsNone(resp.data["group"])

    def test_share_notifies_the_project_members_but_the_actor(self):
        self.client.force_authenticate(self.owner)
        self.client.post(self.url, {"project": str(self.project.uuid)})
        recipients = set(
            Notification.objects.filter(origin="files").values_list(
                "recipient__username", flat=True
            )
        )
        self.assertEqual(recipients, {"member", "grouped"})

    def test_a_project_the_owner_cannot_open_answers_like_an_unknown_one(self):
        secret = create_project(self.member, name="Secret")
        self.client.force_authenticate(self.owner)

        def answer(project_uuid):
            resp = self.client.post(self.url, {"project": str(project_uuid)})
            # The refusal quotes the uuid it was sent, the one thing that may differ.
            return resp.status_code, resp.content.replace(
                str(project_uuid).encode(), b"<uuid>"
            )

        hidden = answer(secret.uuid)
        self.assertEqual(hidden[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(hidden, answer(uuid.uuid4()))
        self.assertFalse(FileShare.objects.exists())

    def test_malformed_project_id_is_400(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.post(self.url, {"project": "not-a-uuid"})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("project", resp.data)

    def test_two_targets_at_once_is_400(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.post(
            self.url, {"project": str(self.project.uuid), "group": self.team.pk}
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unshare_removes_the_project_share(self):
        share = self._share_with_project()
        self.client.force_authenticate(self.owner)
        resp = self.client.delete(f"/api/v1/files/shares/{share.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(FileShare.objects.exists())

    def test_shares_lists_the_project_entry(self):
        self._share_with_project("rw")
        self.client.force_authenticate(self.owner)
        resp = self.client.get(f"/api/v1/files/{self.file.uuid}/shares")
        (entry,) = resp.data
        self.assertEqual(entry["project"]["uuid"], str(self.project.uuid))
        self.assertEqual(entry["project"]["name"], "Website")
        self.assertIsNone(entry["user"])
        self.assertIsNone(entry["group"])
        self.assertEqual(entry["permission"], "rw")

    def test_member_reads_the_content_through_the_project_share(self):
        self._share_with_project()
        url = f"/api/v1/files/{self.file.uuid}/content"
        self.client.force_authenticate(self.member)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.client.force_authenticate(self.outsider)
        resp = self.client.get(url)
        self.assertIn(
            resp.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND)
        )


class ProjectShareFanOutTests(ProjectShareFixtures, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_mentionable_users_include_the_project_members(self):
        self._share_with_project()
        names = [u.username for u in mentionable_users(self.file)]
        self.assertEqual(names, ["grouped", "member", "owner"])

    def test_sse_event_reaches_the_project_members(self):
        self._share_with_project()
        member_stream = OpenStream(self.member, SLUG)
        grouped_stream = OpenStream(self.grouped, SLUG)
        outsider_stream = OpenStream(self.outsider, SLUG)
        with held_subscribers(), self.captureOnCommitCallbacks(execute=True):
            emit(FileUpdated, self.file, actor=self.owner)
        self.assertEqual(len(member_stream.wake()), 1)
        self.assertEqual(len(grouped_stream.wake()), 1)
        self.assertEqual(outsider_stream.wake(), [])
