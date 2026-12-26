from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.files.serializers import FileSerializer
from workspace.files.services import tree

User = get_user_model()


class FileSerializerIsViewableTests(APITestCase):
    """get_is_viewable must mirror File.is_viewable."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="viewuser", email="view@example.com", password="testpass123"
        )

    def test_a_declared_mime_type_does_not_promise_a_viewer(self):
        """Open is offered exactly when the viewer page finds a viewer: content
        the detection cannot place has none, whatever type it was declared as."""
        self.client.force_login(self.user)
        for name, viewable in (("photo", False), ("photo.jpg", True)):
            with self.subTest(name=name):
                file_obj = tree.create_file(
                    self.user,
                    name,
                    content=ContentFile(b"\xff\xd8\xff", name=name),
                    mime_type="image/jpeg",
                )
                self.assertEqual(file_obj.type, "unknown")

                self.assertIs(file_obj.is_viewable(), viewable)
                self.assertIs(FileSerializer().get_is_viewable(file_obj), viewable)
                actions = self.client.post(
                    "/api/v1/files/available-actions",
                    {"uuids": [str(file_obj.uuid)]},
                    format="json",
                ).json()["files"][str(file_obj.uuid)]
                self.assertIs("view" in actions, viewable)
                page = self.client.get(
                    f"/files/view/{file_obj.uuid}", headers={"X-Alpine-Request": "true"}
                )
                self.assertEqual(page.status_code, 200 if viewable else 400)

    def test_is_viewable_false_for_folder(self):
        folder = File(
            owner=self.user,
            name="Docs",
            node_type=File.NodeType.FOLDER,
        )
        self.assertFalse(FileSerializer().get_is_viewable(folder))


class FileSerializerCreateTests(APITestCase):
    """Tests for FileSerializer.create - ensures it delegates to the tree services."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", email="test@example.com", password="testpass123"
        )
        self.client.force_authenticate(user=self.user)

    # ── Folder creation ───────────────────────────────────

    def test_create_folder_end_to_end(self):
        """create(node_type=folder) works end-to-end through the API."""
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "TestFolder",
                "node_type": "folder",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["name"], "TestFolder")
        self.assertEqual(response.data["node_type"], "folder")

    @patch("workspace.files.services.tree.create_folder", wraps=tree.create_folder)
    def test_create_folder_calls_create_folder(self, mock_create_folder):
        """Verify tree.create_folder is called with correct args."""
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "Docs",
                "node_type": "folder",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mock_create_folder.assert_called_once()
        call_kwargs = mock_create_folder.call_args
        self.assertEqual(call_kwargs.kwargs["name"], "Docs")
        self.assertEqual(call_kwargs.kwargs["owner"], self.user)

    @patch("workspace.files.services.tree.create_folder", wraps=tree.create_folder)
    def test_create_folder_passes_icon_and_color(self, mock_create_folder):
        """Icon and color must be forwarded to tree.create_folder."""
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "Notes",
                "node_type": "folder",
                "icon": "book",
                "color": "success",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        call_kwargs = mock_create_folder.call_args.kwargs
        self.assertEqual(call_kwargs["icon"], "book")
        self.assertEqual(call_kwargs["color"], "success")

    @patch("workspace.files.services.tree.create_folder", wraps=tree.create_folder)
    def test_create_nested_folder_passes_parent(self, mock_create_folder):
        """Parent folder must be forwarded to tree.create_folder."""
        parent = File.objects.create(
            owner=self.user, name="Root", node_type=File.NodeType.FOLDER
        )
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "Sub",
                "node_type": "folder",
                "parent": str(parent.uuid),
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(mock_create_folder.call_args.kwargs["parent"], parent)

    def test_create_folder_creates_directory_on_disk(self):
        """Folder creation via API must create the directory on storage."""
        with patch(
            "workspace.files.services.storage_ops.ensure_folder_on_storage"
        ) as mock_ensure:
            response = self.client.post(
                "/api/v1/files",
                {
                    "name": "DiskFolder",
                    "node_type": "folder",
                },
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mock_ensure.assert_called_once()
        created_folder = mock_ensure.call_args[0][0]
        self.assertEqual(created_folder.name, "DiskFolder")

    # ── File creation ─────────────────────────────────────

    @patch("workspace.files.services.tree.create_file", wraps=tree.create_file)
    def test_create_file_calls_create_file(self, mock_create_file):
        """Verify tree.create_file is called for file nodes."""
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "note.md",
                "node_type": "file",
                "mime_type": "text/markdown",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mock_create_file.assert_called_once()
        call_kwargs = mock_create_file.call_args.kwargs
        self.assertEqual(call_kwargs["name"], "note.md")
        self.assertEqual(call_kwargs["mime_type"], "text/markdown")

    def test_create_file_with_content(self):
        """File creation with content must set size and mime_type."""
        content = ContentFile(b"Hello World", name="test.txt")
        response = self.client.post(
            "/api/v1/files",
            {
                "name": "test.txt",
                "node_type": "file",
                "file": content,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["name"], "test.txt")
        self.assertEqual(response.data["size"], 11)
        self.assertEqual(response.data["mime_type"], "text/plain")
        self.assertNotIn("file", response.data)

    def test_create_file_without_bytes_is_an_empty_file(self):
        response = self.client.post(
            "/api/v1/files", {"name": "empty.md", "node_type": "file"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["size"], 0)
        created = File.objects.get(pk=response.data["uuid"])
        with created.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"")

    # ── Validation ────────────────────────────────────────

    def test_create_folder_does_not_call_create_file(self):
        """Folder creation must not invoke tree.create_file."""
        with patch("workspace.files.services.tree.create_file") as mock_file:
            self.client.post(
                "/api/v1/files",
                {
                    "name": "OnlyFolder",
                    "node_type": "folder",
                },
                format="json",
            )

        mock_file.assert_not_called()

    def test_create_file_does_not_call_create_folder(self):
        """File creation must not invoke tree.create_folder."""
        with patch("workspace.files.services.tree.create_folder") as mock_folder:
            self.client.post(
                "/api/v1/files",
                {
                    "name": "only_file.txt",
                    "node_type": "file",
                },
                format="json",
            )

        mock_folder.assert_not_called()


class FileSerializerTypeDisplayTests(APITestCase):
    """type_icon / type_color / has_thumbnail let a client render an entry
    without re-encoding the file type registry."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="displayuser", email="display@example.com", password="pw"
        )

    def _data(self, **kwargs):
        from workspace.files.queries import annotate_for_serializer

        node = File.objects.create(owner=self.user, **kwargs)
        qs = annotate_for_serializer(File.objects.filter(pk=node.pk), self.user)
        return FileSerializer(qs.get()).data

    def test_file_icon_and_color_come_from_the_registry(self):
        from workspace.files.services.filetype import get_color, get_icon

        data = self._data(name="q.csv", node_type=File.NodeType.FILE, type="csv")

        self.assertEqual(data["type_icon"], get_icon("csv"))
        self.assertEqual(data["type_color"], get_color("csv"))
        # The override the picker's own cascade never knew about.
        self.assertEqual(data["type_icon"], "file-spreadsheet")

    def test_folder_uses_its_own_icon_and_color(self):
        data = self._data(
            name="d", node_type=File.NodeType.FOLDER, icon="star", color="text-info"
        )

        self.assertEqual(data["type_icon"], "star")
        self.assertEqual(data["type_color"], "text-info")

    def test_folder_defaults_match_the_browser_row(self):
        data = self._data(name="d", node_type=File.NodeType.FOLDER)

        self.assertEqual(data["type_icon"], "folder")
        self.assertEqual(data["type_color"], "text-warning")

    def test_has_thumbnail_is_exposed(self):
        data = self._data(
            name="p.png", node_type=File.NodeType.FILE, type="png", has_thumbnail=True
        )

        self.assertTrue(data["has_thumbnail"])
