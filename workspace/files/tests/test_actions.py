import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.actions import ActionRegistry
from workspace.files.actions.base import ActionCategory
from workspace.files.models import File, FileFavorite, FileShare
from workspace.files.queries import FilePermission

MANAGE = FilePermission.MANAGE
EDIT = FilePermission.EDIT
WRITE = FilePermission.WRITE
VIEW = FilePermission.VIEW

User = get_user_model()


def _make_file(owner, **kwargs):
    """Create an unsaved File with common defaults and annotations."""
    defaults = {
        "name": "test.txt",
        "node_type": "file",
        "mime_type": "text/plain",
        "type": "txt",
    }
    defaults.update(kwargs)
    f = File(owner=owner, **defaults)
    # Attach default annotations
    f.is_favorite = getattr(f, "is_favorite", False)
    f.is_pinned = getattr(f, "is_pinned", False)
    f.is_shared = getattr(f, "is_shared", False)
    f.has_children = getattr(f, "has_children", False)
    f.deleted_at = getattr(f, "deleted_at", None)
    return f


def _make_folder(owner, **kwargs):
    """Create an unsaved folder File with common defaults and annotations."""
    defaults = {"name": "Dir", "node_type": "folder"}
    defaults.update(kwargs)
    return _make_file(owner, **defaults)


class ActionRegistryTests(TestCase):
    """Tests for ActionRegistry metadata and structure."""

    def test_all_actions_registered(self):
        expected_ids = {
            "view",
            "open",
            "open_new_tab",
            "open_target",
            "download",
            "copy_link",
            "toggle_favorite",
            "toggle_pin",
            "customize_icon",
            "toggle_sensitive",
            "manage_tags",
            "share",
            "create_shortcut",
            "rename",
            "cut",
            "copy",
            "paste_into",
            "edit_image",
            "ai_edit_image",
            "extract",
            "optimize",
            "properties",
            "analyze_storage",
            "remove_own_share",
            "delete",
            "restore",
            "purge",
        }
        all_actions = ActionRegistry.all()
        actual_ids = {a.id for a in all_actions}
        self.assertEqual(expected_ids, actual_ids)

    def test_no_duplicate_ids(self):
        all_actions = ActionRegistry.all()
        ids = [a.id for a in all_actions]
        self.assertEqual(len(ids), len(set(ids)))

    def test_all_have_required_metadata(self):
        for action in ActionRegistry.all():
            self.assertTrue(action.id, f"Action missing id: {action}")
            self.assertTrue(action.label, f"Action {action.id} missing label")
            self.assertTrue(action.icon, f"Action {action.id} missing icon")
            self.assertIsInstance(action.category, ActionCategory)
            self.assertIsInstance(action.node_types, tuple)
            self.assertGreater(
                len(action.node_types), 0, f"Action {action.id} has no node_types"
            )

    def test_registration_order(self):
        all_actions = ActionRegistry.all()
        self.assertEqual(all_actions[0].id, "view")
        self.assertEqual(all_actions[-1].id, "purge")

    def test_category_order_contiguous(self):
        """Actions within each category should be contiguous."""
        all_actions = ActionRegistry.all()
        seen_categories = []
        for action in all_actions:
            cat = action.category
            if not seen_categories or seen_categories[-1] != cat:
                seen_categories.append(cat)
        # Each category should appear exactly once in seen_categories
        self.assertEqual(len(seen_categories), len(set(seen_categories)))

    def test_get_existing_action(self):
        action = ActionRegistry.get("view")
        self.assertIsNotNone(action)
        self.assertEqual(action.id, "view")

    def test_get_nonexistent_action(self):
        action = ActionRegistry.get("nonexistent")
        self.assertIsNone(action)


class GetAvailableActionsTests(TestCase):
    """Integration tests for ActionRegistry.get_available_actions."""

    def setUp(self):
        self.user = User(pk=1)
        self.other = User(pk=2)

    def test_owner_file_actions(self):
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.user,
            f,
            permission=MANAGE,
        )
        action_ids = [a["id"] for a in actions]
        # Owner of a viewable file should see all non-trash, non-folder actions
        self.assertIn("view", action_ids)
        self.assertIn("open_new_tab", action_ids)
        self.assertIn("download", action_ids)
        self.assertIn("copy_link", action_ids)
        self.assertIn("toggle_favorite", action_ids)
        self.assertIn("share", action_ids)
        self.assertIn("rename", action_ids)
        self.assertIn("cut", action_ids)
        self.assertIn("copy", action_ids)
        self.assertIn("properties", action_ids)
        self.assertIn("delete", action_ids)
        # Should not see folder-only or trash actions
        self.assertNotIn("open", action_ids)
        self.assertNotIn("toggle_pin", action_ids)
        self.assertNotIn("paste_into", action_ids)
        self.assertNotIn("restore", action_ids)
        self.assertNotIn("purge", action_ids)

    def test_owner_folder_actions(self):
        folder = _make_folder(self.user)
        actions = ActionRegistry.get_available_actions(
            self.user,
            folder,
            permission=MANAGE,
        )
        action_ids = [a["id"] for a in actions]
        self.assertIn("open", action_ids)
        self.assertIn("download", action_ids)
        self.assertIn("toggle_favorite", action_ids)
        self.assertIn("toggle_pin", action_ids)
        self.assertIn("rename", action_ids)
        self.assertIn("paste_into", action_ids)
        self.assertIn("properties", action_ids)
        self.assertIn("delete", action_ids)
        self.assertIn("share", action_ids)
        # Should not see file-only actions
        self.assertNotIn("view", action_ids)
        self.assertNotIn("open_new_tab", action_ids)
        self.assertNotIn("copy_link", action_ids)

    def test_shared_ro_file_actions(self):
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.other,
            f,
            permission=VIEW,
        )
        action_ids = [a["id"] for a in actions]
        self.assertIn("view", action_ids)
        self.assertIn("download", action_ids)
        self.assertIn("toggle_favorite", action_ids)
        self.assertIn("properties", action_ids)
        # Should not see owner-only actions
        self.assertNotIn("rename", action_ids)
        self.assertNotIn("cut", action_ids)
        self.assertNotIn("copy", action_ids)
        self.assertNotIn("delete", action_ids)
        self.assertNotIn("share", action_ids)

    def test_shared_rw_file_actions(self):
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.other,
            f,
            permission=WRITE,
        )
        action_ids = [a["id"] for a in actions]
        # RW shared still can't rename, delete, share - same as RO for menu actions
        self.assertNotIn("rename", action_ids)
        self.assertNotIn("delete", action_ids)
        self.assertNotIn("share", action_ids)

    def test_trash_file_actions(self):
        f = _make_file(self.user)
        f.deleted_at = timezone.now()
        actions = ActionRegistry.get_available_actions(
            self.user,
            f,
            permission=MANAGE,
        )
        action_ids = [a["id"] for a in actions]
        self.assertIn("restore", action_ids)
        self.assertIn("purge", action_ids)
        # Opened read-only from the trash, but nothing else of a live file
        self.assertIn("view", action_ids)
        self.assertNotIn("download", action_ids)
        self.assertNotIn("rename", action_ids)
        self.assertNotIn("delete", action_ids)

    def test_no_access_returns_empty(self):
        f = _make_file(self.user)
        actions = ActionRegistry.get_available_actions(
            self.other,
            f,
            permission=None,
        )
        # No share permission - only actions that don't require access
        # For file: no actions should be available without owner or share
        action_ids = [a["id"] for a in actions]
        self.assertNotIn("view", action_ids)
        self.assertNotIn("download", action_ids)
        self.assertNotIn("rename", action_ids)

    def test_serialized_format(self):
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.user,
            f,
            permission=MANAGE,
        )
        for action in actions:
            self.assertIn("id", action)
            self.assertIn("label", action)
            self.assertIn("icon", action)
            self.assertIn("category", action)
            self.assertIn("shortcut", action)
            self.assertIn("css_class", action)
            self.assertIn("bulk", action)

    def test_bulk_flag_in_serialized(self):
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.user,
            f,
            permission=MANAGE,
        )
        by_id = {a["id"]: a for a in actions}
        self.assertTrue(by_id["download"]["bulk"])
        self.assertTrue(by_id["delete"]["bulk"])
        self.assertFalse(by_id["rename"]["bulk"])
        self.assertFalse(by_id["view"]["bulk"])

    def test_categories_grouped(self):
        """Actions should be grouped by category with no interleaving."""
        f = _make_file(self.user, mime_type="text/plain")
        actions = ActionRegistry.get_available_actions(
            self.user,
            f,
            permission=MANAGE,
        )
        seen = []
        for a in actions:
            cat = a["category"]
            if not seen or seen[-1] != cat:
                seen.append(cat)
        self.assertEqual(len(seen), len(set(seen)))


class IsActionAvailableTests(TestCase):
    """Tests for ActionRegistry.is_action_available."""

    def setUp(self):
        self.user = User(pk=1)
        self.other = User(pk=2)

    def test_available(self):
        f = _make_file(self.user)
        self.assertTrue(
            ActionRegistry.is_action_available(
                "download",
                self.user,
                f,
                permission=MANAGE,
            )
        )

    def test_not_available_wrong_node_type(self):
        folder = _make_folder(self.user)
        self.assertFalse(
            ActionRegistry.is_action_available(
                "view",
                self.user,
                folder,
                permission=MANAGE,
            )
        )

    def test_not_available_no_permission(self):
        f = _make_file(self.user)
        self.assertFalse(
            ActionRegistry.is_action_available(
                "rename",
                self.other,
                f,
                permission=None,
            )
        )

    def test_nonexistent_action(self):
        f = _make_file(self.user)
        self.assertFalse(
            ActionRegistry.is_action_available(
                "nonexistent",
                self.user,
                f,
                permission=MANAGE,
            )
        )


class CustomizeIconActionTests(TestCase):
    """Who may change the icon and the color a folder is drawn with."""

    def setUp(self):
        self.user = User(pk=1)

    def available(self, node, permission):
        return ActionRegistry.is_action_available(
            "customize_icon", self.user, node, permission=permission
        )

    def test_an_editor_of_a_folder_may(self):
        self.assertTrue(self.available(_make_folder(self.user), EDIT))
        self.assertTrue(self.available(_make_folder(self.user), MANAGE))

    def test_who_only_reads_or_writes_into_it_may_not(self):
        self.assertFalse(self.available(_make_folder(self.user), WRITE))
        self.assertFalse(self.available(_make_folder(self.user), VIEW))

    def test_a_file_is_drawn_with_its_type_icon(self):
        self.assertFalse(self.available(_make_file(self.user), MANAGE))

    def test_a_trashed_folder_may_not(self):
        folder = _make_folder(self.user, deleted_at=timezone.now())
        self.assertFalse(self.available(folder, MANAGE))


class SerializerIntegrationTests(APITestCase):
    """Tests that the FileSerializer no longer includes actions."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner",
            email="owner@example.com",
            password="pass123",
        )

    def test_file_has_no_actions_field(self):
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner,
            name="doc.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"hello", name="doc.txt"),
        )
        resp = self.client.get(f"/api/v1/files/{f.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertNotIn("actions", data)

    def test_folder_has_no_actions_field(self):
        self.client.force_authenticate(user=self.owner)
        folder = File.objects.create(
            owner=self.owner,
            name="Folder",
            node_type=File.NodeType.FOLDER,
        )
        resp = self.client.get(f"/api/v1/files/{folder.uuid}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertNotIn("actions", data)


class BulkFlagTests(TestCase):
    """Verify the expected actions have supports_bulk=True."""

    EXPECTED_BULK = {
        "toggle_favorite",
        "toggle_pin",
        "toggle_sensitive",
        "download",
        "cut",
        "copy",
        "optimize",
        "delete",
        "restore",
        "purge",
    }

    def test_bulk_actions_flagged(self):
        for action in ActionRegistry.all():
            if action.id in self.EXPECTED_BULK:
                self.assertTrue(
                    action.supports_bulk,
                    f"{action.id} should have supports_bulk=True",
                )
            else:
                self.assertFalse(
                    action.supports_bulk,
                    f"{action.id} should have supports_bulk=False",
                )

    def test_bulk_count(self):
        bulk = [a for a in ActionRegistry.all() if a.supports_bulk]
        self.assertEqual(len(bulk), len(self.EXPECTED_BULK))


class BulkFlagSerializationTests(TestCase):
    """Tests that the bulk flag is correctly serialized."""

    def setUp(self):
        self.user = User(pk=1)

    def test_bulk_flag_present_in_serialize(self):
        f = _make_file(self.user)
        for action in ActionRegistry.all():
            if "file" not in action.node_types:
                continue
            data = action.serialize(f)
            self.assertIn("bulk", data, f"{action.id} serialize() missing 'bulk'")
            self.assertIsInstance(data["bulk"], bool)

    def test_bulk_true_for_bulk_actions(self):
        f = _make_file(self.user)
        action = ActionRegistry.get("download")
        self.assertTrue(action.serialize(f)["bulk"])

    def test_bulk_false_for_non_bulk_actions(self):
        f = _make_file(self.user)
        action = ActionRegistry.get("rename")
        self.assertFalse(action.serialize(f)["bulk"])


def actions_of(payload, uuid):
    """The action objects the endpoint's catalogue resolves for ``uuid``."""
    return [payload["actions"][key] for key in payload["files"][uuid]]


class FilesActionsEndpointTests(APITestCase):
    """Tests for POST /api/v1/files/available-actions."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="bulkowner",
            email="bulk@example.com",
            password="pass123",
        )
        self.other = User.objects.create_user(
            username="bulkother",
            email="bulkother@example.com",
            password="pass123",
        )

    def test_an_item_that_is_not_a_uuid_is_a_400(self):
        self.client.force_authenticate(user=self.owner)
        for uuids in (["not-a-uuid"], [{}], "not-a-list"):
            with self.subTest(uuids=uuids):
                resp = self.client.post(
                    "/api/v1/files/available-actions", {"uuids": uuids}, format="json"
                )
                self.assertEqual(resp.status_code, 400)
                self.assertIn("uuids", resp.json())

    def test_basic_request(self):
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner,
            name="a.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"a", name="a.txt"),
        )
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertEqual(set(data), {"actions", "files"})
        # Keyed by UUID
        self.assertIn(str(f.uuid), data["files"])
        actions = actions_of(data, str(f.uuid))
        self.assertIsInstance(actions, list)
        action_ids = [a["id"] for a in actions]
        self.assertIn("download", action_ids)
        self.assertIn("delete", action_ids)

    def test_actions_are_a_catalogue_keyed_per_file(self):
        """The same action is described once and referenced by key; an action
        whose serialization follows the file's state gets one key per
        variant."""
        self.client.force_authenticate(user=self.owner)
        plain = File.objects.create(
            owner=self.owner,
            name="plain.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"p", name="plain.txt"),
        )
        starred = File.objects.create(
            owner=self.owner,
            name="starred.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"s", name="starred.txt"),
        )
        FileFavorite.objects.create(owner=self.owner, file=starred)

        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(plain.uuid), str(starred.uuid)]},
            format="json",
        )
        data = resp.json()
        plain_keys = data["files"][str(plain.uuid)]
        starred_keys = data["files"][str(starred.uuid)]

        # Shared actions resolve to the very same catalogue entry.
        self.assertIn("download", plain_keys)
        self.assertIn("download", starred_keys)
        # The favourite toggle differs by state, so each file gets its own key.
        self.assertIn("toggle_favorite", plain_keys)
        self.assertIn("toggle_favorite#2", starred_keys)
        self.assertNotIn("toggle_favorite#2", plain_keys)
        self.assertEqual(
            data["actions"]["toggle_favorite"]["state"], {"is_favorite": False}
        )
        self.assertEqual(
            data["actions"]["toggle_favorite#2"]["state"], {"is_favorite": True}
        )
        self.assertEqual(data["actions"]["toggle_favorite#2"]["id"], "toggle_favorite")
        # Every key resolves, and the catalogue holds nothing unreferenced.
        referenced = set(plain_keys) | set(starred_keys)
        self.assertEqual(set(data["actions"]), referenced)

    def test_per_uuid_actions(self):
        """Each UUID gets its own action list."""
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner,
            name="f.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"f", name="f.txt"),
        )
        folder = File.objects.create(
            owner=self.owner,
            name="Dir",
            node_type=File.NodeType.FOLDER,
        )
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid), str(folder.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        file_ids = [a["id"] for a in actions_of(data, str(f.uuid))]
        folder_ids = [a["id"] for a in actions_of(data, str(folder.uuid))]
        # Share is available on both now that folders can hold a share link;
        # toggle_pin stays folder-only.
        self.assertIn("share", file_ids)
        self.assertIn("share", folder_ids)
        self.assertIn("toggle_pin", folder_ids)
        self.assertNotIn("toggle_pin", file_ids)

    def test_actions_include_bulk_flag(self):
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner,
            name="b.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"b", name="b.txt"),
        )
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid)]},
            format="json",
        )
        data = resp.json()
        for action in actions_of(data, str(f.uuid)):
            self.assertIn("bulk", action)

    def test_empty_uuids(self):
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": []},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_missing_uuids(self):
        self.client.force_authenticate(user=self.owner)
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unknown_uuid_has_no_action(self):
        self.client.force_authenticate(user=self.owner)
        ghost = "00000000-0000-0000-0000-000000000000"
        resp = self.client.post(
            "/api/v1/files/available-actions", {"uuids": [ghost]}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json(), {"actions": {}, "files": {ghost: []}})

    def test_an_unknown_uuid_does_not_cost_the_others_their_answer(self):
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner, name="kept.txt", node_type=File.NodeType.FILE
        )
        ghost = str(uuid.uuid4())
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [ghost, str(f.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertEqual(data["files"][ghost], [])
        self.assertIn("rename", data["files"][str(f.uuid)])

    def test_trash_file_actions(self):
        self.client.force_authenticate(user=self.owner)
        f = File.objects.create(
            owner=self.owner,
            name="trashed.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"x", name="trashed.txt"),
            deleted_at=timezone.now(),
        )
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        action_ids = [a["id"] for a in actions_of(resp.json(), str(f.uuid))]
        self.assertIn("restore", action_ids)
        self.assertIn("purge", action_ids)
        self.assertNotIn("delete", action_ids)

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        self.client.force_authenticate(user=self.other)
        f = File.objects.create(
            owner=self.owner,
            name="private.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"secret", name="private.txt"),
        )

        def answer(file_uuid):
            resp = self.client.post(
                "/api/v1/files/available-actions",
                {"uuids": [str(file_uuid)]},
                format="json",
            )
            # The answer is keyed by the uuid asked, the one thing that may differ.
            return resp.status_code, resp.content.replace(
                str(file_uuid).encode(), b"<uuid>"
            )

        hidden = answer(f.uuid)
        self.assertEqual(hidden, (200, b'{"actions":{},"files":{"<uuid>":[]}}'))
        self.assertEqual(hidden, answer(uuid.uuid4()))

    def test_group_file_actions(self):
        """A group member gets EDIT-level actions on a group file."""
        group = Group.objects.create(name="bulkteam")
        self.other.groups.add(group)
        root = File.objects.create(
            owner=self.owner,
            name="Team",
            node_type=File.NodeType.FOLDER,
            group=group,
        )
        f = File.objects.create(
            owner=self.owner,
            name="team.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"t", name="team.txt"),
            group=group,
            parent=root,
        )
        self.client.force_authenticate(user=self.other)
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        action_ids = [a["id"] for a in actions_of(resp.json(), str(f.uuid))]
        # EDIT level: full CRUD, unlike a read-only share
        self.assertIn("delete", action_ids)
        self.assertIn("rename", action_ids)
        self.assertIn("download", action_ids)

    def test_shared_file_restricted_actions(self):
        f = File.objects.create(
            owner=self.owner,
            name="shared.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            content=ContentFile(b"shared", name="shared.txt"),
        )
        FileShare.objects.create(
            file=f,
            shared_by=self.owner,
            shared_with=self.other,
            permission=FileShare.Permission.READ_ONLY,
        )
        self.client.force_authenticate(user=self.other)
        resp = self.client.post(
            "/api/v1/files/available-actions",
            {"uuids": [str(f.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        action_ids = [a["id"] for a in actions_of(resp.json(), str(f.uuid))]
        self.assertIn("toggle_favorite", action_ids)
        self.assertIn("download", action_ids)
        self.assertNotIn("cut", action_ids)
        self.assertNotIn("delete", action_ids)


class FilesActionsQueryCountTests(APITestCase):
    """POST /api/v1/files/available-actions must not query per file (regression for
    the per-file get_permission N+1)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="qcowner",
            email="qcowner@example.com",
            password="pass123",
        )
        self.member = User.objects.create_user(
            username="qcmember",
            email="qcmember@example.com",
            password="pass123",
        )

    def tearDown(self):
        # is_journal_note reads a cached user setting; LocMemCache is
        # process-global and would leak into other tests otherwise.
        cache.clear()

    def _query_count(self, uuids):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.post(
                "/api/v1/files/available-actions",
                {"uuids": uuids},
                format="json",
            )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return len(ctx.captured_queries)

    def _assert_constant_queries(self, files):
        uuids = [str(f.uuid) for f in files]
        self.client.force_authenticate(user=self.member)
        # Warm the settings cache (is_journal_note) so both measured
        # requests see the same cache state.
        self._query_count(uuids)
        single = self._query_count(uuids[:1])
        batch = self._query_count(uuids)
        self.assertEqual(
            single,
            batch,
            f"query count grew with file count: {single} for 1 file, "
            f"{batch} for {len(files)} files",
        )

    def test_constant_queries_for_shared_files(self):
        files = []
        for i in range(4):
            f = File.objects.create(
                owner=self.owner,
                name=f"s{i}.txt",
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
                content=ContentFile(b"s", name=f"s{i}.txt"),
            )
            FileShare.objects.create(
                file=f,
                shared_by=self.owner,
                shared_with=self.member,
                permission=FileShare.Permission.READ_ONLY,
            )
            files.append(f)
        self._assert_constant_queries(files)

    def test_constant_queries_for_group_files(self):
        group = Group.objects.create(name="qcteam")
        self.member.groups.add(group)
        root = File.objects.create(
            owner=self.owner,
            name="Team",
            node_type=File.NodeType.FOLDER,
            group=group,
        )
        files = [
            File.objects.create(
                owner=self.owner,
                name=f"g{i}.txt",
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
                content=ContentFile(b"g", name=f"g{i}.txt"),
                group=group,
                parent=root,
            )
            for i in range(4)
        ]
        self._assert_constant_queries(files)
