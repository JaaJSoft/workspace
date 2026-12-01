"""A group's trash belongs to the group.

Restore and purge used to reach personal nodes only, so a group node nobody
could bring back once trashed - not even the member who deleted it. Any
current member now holds EDIT on the group's trashed nodes, the trash lists
them, and a former member gets none of it.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.files.queries import FilePermission, get_permission, trash_permission
from workspace.files.services import trash, tree
from workspace.files.tests.operations import outcome_of, run_operation

User = get_user_model()


class GroupTrashTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pass123")
        self.bob = User.objects.create_user(username="bob", password="pass123")
        self.carol = User.objects.create_user(username="carol", password="pass123")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.bob.groups.add(self.team)
        self.root = tree.create_folder(self.bob, "TeamRoot", group=self.team)
        self.folder = tree.create_folder(self.bob, "Docs", parent=self.root)
        self.doc = tree.create_file(
            self.bob,
            "doc.txt",
            parent=self.folder,
            content=ContentFile(b"hello", name="doc.txt"),
        )
        self.loose = tree.create_file(
            self.bob,
            "loose.txt",
            parent=self.root,
            content=ContentFile(b"loose", name="loose.txt"),
        )
        trash.soft_delete(self.loose, acting_user=self.bob)
        self.loose.refresh_from_db()
        self.client.force_authenticate(self.alice)

    def tearDown(self):
        cache.clear()

    def _live(self, node):
        node.refresh_from_db()
        return node.deleted_at is None

    def test_a_member_restores_a_node_another_member_trashed(self):
        response = run_operation(self.client, "restore", [self.loose])

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertTrue(self._live(self.loose))
        self.assertEqual(self.loose.parent_id, self.root.pk)

    def test_restoring_below_a_trashed_folder_brings_the_folder_back(self):
        trash.soft_delete(self.folder, acting_user=self.bob)
        self.doc.refresh_from_db()

        response = run_operation(self.client, "restore", [self.doc])

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertTrue(self._live(self.doc))
        self.assertTrue(self._live(self.folder))
        self.assertEqual(self.doc.parent_id, self.folder.pk)

    def test_a_member_purges_a_node_another_member_trashed(self):
        response = run_operation(self.client, "purge", [self.loose])

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertFalse(File.objects.filter(pk=self.loose.pk).exists())

    def test_the_trash_lists_the_groups_trashed_nodes(self):
        api = self.client.get("/api/v1/files/trash")
        self.client.force_login(self.alice)
        ui = self.client.get("/files/trash")

        self.assertEqual([n["name"] for n in api.json()], ["loose.txt"])
        self.assertEqual(api.json()[0]["permission"], "edit")
        self.assertEqual([n.name for n in ui.context["nodes"]], ["loose.txt"])

    def test_emptying_the_trash_leaves_other_members_nodes(self):
        mine = tree.create_file(
            self.alice,
            "mine.txt",
            parent=self.root,
            content=ContentFile(b"mine", name="mine.txt"),
        )
        trash.soft_delete(mine, acting_user=self.alice)

        response = run_operation(self.client, "empty_trash")

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertFalse(File.objects.filter(pk=mine.pk).exists())
        self.assertTrue(File.objects.filter(pk=self.loose.pk).exists())

    def test_the_action_registry_offers_restore_and_purge(self):
        response = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.loose.uuid)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        keys = {
            key.split("#")[0] for key in response.json()["files"][str(self.loose.uuid)]
        }
        self.assertLessEqual({"restore", "purge"}, keys)

    def test_a_member_previews_it_from_the_trash(self):
        self.client.force_login(self.alice)

        response = self.client.get(
            f"/files/view/{self.loose.uuid}", HTTP_X_ALPINE_REQUEST="true"
        )

        self.assertEqual(response.status_code, 200)

    def test_a_member_previews_its_content_and_thumbnail(self):
        self.client.force_login(self.alice)

        content = self.client.get(f"/api/v1/files/{self.loose.uuid}/content")
        thumbnail = self.client.get(f"/api/v1/files/{self.loose.uuid}/thumbnail")

        self.assertEqual(content.status_code, 200)
        self.assertEqual(b"".join(content.streaming_content), b"loose")
        # Past the access check: a text file simply has no thumbnail.
        self.assertEqual(thumbnail.status_code, 404)
        self.assertEqual(thumbnail.json(), {"detail": "This file has no thumbnail."})

    def test_trash_rights_stop_at_the_trash(self):
        trash.soft_delete(self.folder, acting_user=self.bob)
        self.folder.refresh_from_db()

        self.assertEqual(trash_permission(self.alice, self.folder), FilePermission.EDIT)
        self.assertIsNone(get_permission(self.alice, self.folder))
        self.assertEqual(trash_permission(self.alice, self.root), FilePermission.EDIT)

    def _assert_locked_out(self, user):
        self.client.force_authenticate(user)
        self.client.force_login(user)

        restore = run_operation(self.client, "restore", [self.loose])
        purge = run_operation(self.client, "purge", [self.loose])
        listed = self.client.get("/api/v1/files/trash")
        ui = self.client.get("/files/trash")
        actions = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(self.loose.uuid)]},
            format="json",
        )
        preview = self.client.get(
            f"/files/view/{self.loose.uuid}", HTTP_X_ALPINE_REQUEST="true"
        )
        content = self.client.get(f"/api/v1/files/{self.loose.uuid}/content")
        thumbnail = self.client.get(f"/api/v1/files/{self.loose.uuid}/thumbnail")

        # Out of reach reads as not there, and gives no name away.
        self.assertEqual(outcome_of(restore), ({"failed": 1}, [("", "not_found")]))
        self.assertEqual(outcome_of(purge), ({"failed": 1}, [("", "not_found")]))
        self.assertEqual(listed.json(), [])
        self.assertEqual(list(ui.context["nodes"]), [])
        self.assertEqual(actions.json()["files"], {str(self.loose.uuid): []})
        self.assertEqual(preview.status_code, 404)
        self.assertEqual(content.status_code, 404)
        self.assertEqual(
            (content.status_code, content.content),
            (thumbnail.status_code, thumbnail.content),
        )
        self.assertTrue(File.objects.filter(pk=self.loose.pk).exists())
        self.assertFalse(self._live(self.loose))

    def test_a_former_member_gets_none_of_it(self):
        self.alice.groups.remove(self.team)

        self._assert_locked_out(self.alice)

    def test_a_former_member_cannot_restore_what_they_owned(self):
        self.bob.groups.remove(self.team)

        self._assert_locked_out(self.bob)

    def test_an_outsider_gets_none_of_it(self):
        self._assert_locked_out(self.carol)
