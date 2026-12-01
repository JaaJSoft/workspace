"""The File object the API answers: its relations as small objects, and what
the caller may do to it."""

import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare
from workspace.files.services import tree

User = get_user_model()

USER_KEYS = {"id", "username", "first_name", "last_name", "avatar_url"}


class FileJsonFixture(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(
            username="alice", password="pw", first_name="Alice", last_name="Martin"
        )
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.docs = tree.create_folder(self.alice, "Docs")
        self.report = tree.create_file(
            self.alice,
            "report.txt",
            parent=self.docs,
            content=ContentFile(b"quarterly", name="report.txt"),
            mime_type="text/plain",
        )
        self.client.force_authenticate(self.alice)

    def read(self, node, user=None):
        if user is not None:
            self.client.force_authenticate(user)
        response = self.client.get(f"/api/v1/files/{node.uuid}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def share(self, node, user, permission):
        return FileShare.objects.create(
            file=node, shared_by=node.owner, shared_with=user, permission=permission
        )


class FileRelationsTests(FileJsonFixture):
    def test_the_owner_is_the_user_summary(self):
        owner = self.read(self.report)["owner"]

        self.assertEqual(set(owner), USER_KEYS)
        self.assertEqual(
            (owner["id"], owner["username"], owner["first_name"], owner["last_name"]),
            (self.alice.pk, "alice", "Alice", "Martin"),
        )

    def test_the_parent_is_its_uuid_and_its_name(self):
        self.assertEqual(
            self.read(self.report)["parent"],
            {"uuid": str(self.docs.uuid), "name": "Docs"},
        )

    def test_a_root_has_no_parent_and_a_personal_node_no_group(self):
        data = self.read(self.docs)

        self.assertIsNone(data["parent"])
        self.assertIsNone(data["group"])

    def test_a_group_node_names_its_group(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        self.bob.groups.add(team)
        root = tree.create_folder(self.bob, "Team", group=team)
        plan = tree.create_file(self.bob, "plan.md", parent=root)

        data = self.read(plan)

        self.assertEqual(data["group"], {"id": team.pk, "name": "Team"})
        self.assertEqual(data["owner"]["username"], "bob")
        self.assertEqual(data["parent"], {"uuid": str(root.uuid), "name": "Team"})
        self.assertEqual(data["path"], "Team/plan.md")

    def test_a_file_and_a_folder_carry_the_same_keys(self):
        self.assertEqual(set(self.read(self.report)), set(self.read(self.docs)))

    def test_the_bytes_are_named_by_a_url_and_never_sent(self):
        data = self.read(self.report)

        self.assertEqual(
            data["content_url"], f"/api/v1/files/{self.report.uuid}/content"
        )
        self.assertNotIn("file", data)
        self.assertIsNone(self.read(self.docs)["content_url"])

    def test_instants_are_utc_and_an_absent_one_is_null(self):
        data = self.read(self.report)

        self.assertTrue(data["created_at"].endswith("Z"))
        self.assertTrue(data["updated_at"].endswith("Z"))
        self.assertIsNone(data["deleted_at"])

    def test_the_list_the_detail_and_the_creation_answer_one_object(self):
        created = self.client.post(
            "/api/v1/files",
            {"name": "New", "node_type": "folder", "parent": str(self.docs.uuid)},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        detail = self.read(File.objects.get(pk=created.json()["uuid"]))
        (listed,) = self.client.get(
            "/api/v1/files", {"parent": str(self.docs.uuid), "node_type": "folder"}
        ).json()

        self.assertEqual(created.json(), detail)
        self.assertEqual(listed, detail)


class FilePermissionFieldTests(FileJsonFixture):
    def test_the_owner_manages(self):
        self.assertEqual(self.read(self.report)["permission"], "manage")

    def test_a_share_gives_view_or_write(self):
        carol = User.objects.create_user(username="carol", password="pw")
        self.share(self.report, self.bob, FileShare.Permission.READ_ONLY)
        self.share(self.report, carol, FileShare.Permission.READ_WRITE)

        self.assertEqual(self.read(self.report, self.bob)["permission"], "view")
        self.assertEqual(self.read(self.report, carol)["permission"], "write")

    def test_a_group_member_edits_what_another_member_owns(self):
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        self.bob.groups.add(team)
        root = tree.create_folder(self.bob, "Team", group=team)
        plan = tree.create_file(self.bob, "plan.md", parent=root)

        self.assertEqual(self.read(plan, self.alice)["permission"], "edit")
        self.assertEqual(self.read(plan, self.bob)["permission"], "manage")

    def test_the_list_gives_each_row_its_own(self):
        theirs = tree.create_file(self.bob, "theirs.txt")
        self.share(theirs, self.alice, FileShare.Permission.READ_WRITE)

        rows = self.client.get("/api/v1/files", {"node_type": "file"}).json()

        self.assertEqual(
            {row["name"]: row["permission"] for row in rows},
            {"report.txt": "manage", "theirs.txt": "write"},
        )

    def test_the_highest_of_two_shares_wins(self):
        team = Group.objects.create(name="Readers")
        self.bob.groups.add(team)
        self.share(self.report, self.bob, FileShare.Permission.READ_WRITE)
        FileShare.objects.create(
            file=self.report,
            shared_by=self.alice,
            shared_with_group=team,
            permission=FileShare.Permission.READ_ONLY,
        )

        self.assertEqual(self.read(self.report, self.bob)["permission"], "write")


class SharedFileReadTests(FileJsonFixture):
    """Someone a file is shared with reads it at its own address."""

    def test_a_recipient_reads_the_file(self):
        self.share(self.report, self.bob, FileShare.Permission.READ_ONLY)

        data = self.read(self.report, self.bob)

        self.assertEqual(data["name"], "report.txt")
        self.assertEqual(data["owner"]["username"], "alice")
        self.assertTrue(data["is_shared"])

    def test_the_folder_above_it_stays_unknown_to_them(self):
        self.share(self.report, self.bob, FileShare.Permission.READ_WRITE)
        self.client.force_authenticate(self.bob)

        hidden = self.client.get(f"/api/v1/files/{self.docs.uuid}")
        absent = self.client.get(f"/api/v1/files/{uuid.uuid4()}")

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_revoked_share_takes_the_file_away(self):
        share = self.share(self.report, self.bob, FileShare.Permission.READ_ONLY)
        share.delete()
        self.client.force_authenticate(self.bob)

        response = self.client.get(f"/api/v1/files/{self.report.uuid}")

        self.assertEqual(response.status_code, 404)


class SensitiveFieldTests(FileJsonFixture):
    def test_a_file_nothing_rates_is_not_sensitive(self):
        self.assertIs(self.read(self.report)["is_sensitive"], False)
        self.assertIs(self.read(self.docs)["is_sensitive"], False)

    def test_marking_a_file_nothing_rates_is_refused(self):
        response = self.client.patch(
            f"/api/v1/files/{self.report.uuid}", {"is_sensitive": True}, format="json"
        )

        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.json())

    def test_a_file_is_not_marked_as_it_is_created(self):
        response = self.client.post(
            "/api/v1/files",
            {"name": "new.txt", "node_type": "file", "is_sensitive": True},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["is_sensitive"])
        self.assertFalse(File.objects.filter(name="new.txt").exists())
