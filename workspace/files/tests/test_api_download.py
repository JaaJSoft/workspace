import io
import uuid
import zipfile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files.models import File, FileScan
from workspace.files.services import trash

User = get_user_model()


class DownloadAPITests(APITestCase):
    """Tests for the download endpoint."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", email="test@example.com", password="testpass123"
        )
        self.other_user = User.objects.create_user(
            username="otheruser", email="other@example.com", password="testpass123"
        )
        self.client.force_authenticate(user=self.user)

    def test_download_file(self):
        """Test downloading a single file returns attachment disposition."""
        file_obj = File(
            owner=self.user,
            name="report.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        file_obj.content = ContentFile(b"Hello World", name="report.txt")
        file_obj.size = 11
        file_obj.save()

        response = self.client.get(f"/api/v1/files/{file_obj.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("report.txt", response["Content-Disposition"])
        self.assertEqual(b"".join(response.streaming_content), b"Hello World")

    def test_download_file_no_content(self):
        """Test downloading a file without content returns 404."""
        file_obj = File.objects.create(
            owner=self.user,
            name="empty.txt",
            node_type=File.NodeType.FILE,
        )

        response = self.client.get(f"/api/v1/files/{file_obj.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_download_folder_zip(self):
        """Test downloading a folder returns a valid ZIP with correct content."""

        folder = File.objects.create(
            owner=self.user,
            name="Reports",
            node_type=File.NodeType.FOLDER,
        )
        child = File(
            owner=self.user,
            name="data.txt",
            node_type=File.NodeType.FILE,
            parent=folder,
            mime_type="text/plain",
        )
        child.content = ContentFile(b"file content", name="data.txt")
        child.size = 12
        child.save()

        response = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("Reports.zip", response["Content-Disposition"])

        buf = io.BytesIO(b"".join(response.streaming_content))
        with zipfile.ZipFile(buf) as zf:
            names = zf.namelist()
            self.assertIn("data.txt", names)
            self.assertEqual(zf.read("data.txt"), b"file content")

    def test_download_folder_excludes_trashed(self):
        """Test that trashed files inside a folder are excluded from the ZIP."""

        folder = File.objects.create(
            owner=self.user,
            name="Mixed",
            node_type=File.NodeType.FOLDER,
        )
        active = File(
            owner=self.user,
            name="active.txt",
            node_type=File.NodeType.FILE,
            parent=folder,
            mime_type="text/plain",
        )
        active.content = ContentFile(b"keep", name="active.txt")
        active.size = 4
        active.save()

        trashed = File(
            owner=self.user,
            name="trashed.txt",
            node_type=File.NodeType.FILE,
            parent=folder,
            mime_type="text/plain",
        )
        trashed.content = ContentFile(b"gone", name="trashed.txt")
        trashed.size = 4
        trashed.save()
        trash.soft_delete(trashed)

        response = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        buf = io.BytesIO(b"".join(response.streaming_content))
        with zipfile.ZipFile(buf) as zf:
            names = zf.namelist()
            self.assertIn("active.txt", names)
            self.assertNotIn("trashed.txt", names)

    def test_download_folder_nested_structure(self):
        """Test that nested folder structure is preserved in the ZIP."""

        root = File.objects.create(
            owner=self.user,
            name="Root",
            node_type=File.NodeType.FOLDER,
        )
        sub = File.objects.create(
            owner=self.user,
            name="Sub",
            node_type=File.NodeType.FOLDER,
            parent=root,
        )
        deep_file = File(
            owner=self.user,
            name="deep.txt",
            node_type=File.NodeType.FILE,
            parent=sub,
            mime_type="text/plain",
        )
        deep_file.content = ContentFile(b"nested", name="deep.txt")
        deep_file.size = 6
        deep_file.save()

        response = self.client.get(f"/api/v1/files/{root.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        buf = io.BytesIO(b"".join(response.streaming_content))
        with zipfile.ZipFile(buf) as zf:
            names = zf.namelist()
            self.assertIn("Sub/deep.txt", names)
            self.assertEqual(zf.read("Sub/deep.txt"), b"nested")

    def test_download_other_user_file(self):
        """Test that downloading another user's file returns 404."""
        other_file = File(
            owner=self.other_user,
            name="secret.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        other_file.content = ContentFile(b"secret", name="secret.txt")
        other_file.size = 6
        other_file.save()

        response = self.client.get(f"/api/v1/files/{other_file.uuid}/download")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class BulkDownloadAPITests(APITestCase):
    """Tests for POST /api/v1/files/download."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="bulkuser",
            email="bulk@example.com",
            password="pass",
        )
        self.client.force_authenticate(user=self.user)
        # Two flat files at the user root
        self.file_a = File(
            owner=self.user,
            name="a.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        self.file_a.content = ContentFile(b"AAAA", name="a.txt")
        self.file_a.size = 4
        self.file_a.save()
        self.file_b = File(
            owner=self.user,
            name="b.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        self.file_b.content = ContentFile(b"BBBB", name="b.txt")
        self.file_b.size = 4
        self.file_b.save()

    def _read_zip(self, response):

        if hasattr(response, "streaming_content"):
            body = b"".join(response.streaming_content)
        else:
            body = response.content
        return zipfile.ZipFile(io.BytesIO(body))

    def test_bulk_download_two_flat_files(self):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid), str(self.file_b.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "application/zip")
        self.assertIn("download.zip", resp["Content-Disposition"])
        with self._read_zip(resp) as zf:
            names = zf.namelist()
            self.assertIn("a.txt", names)
            self.assertIn("b.txt", names)
            self.assertEqual(zf.read("a.txt"), b"AAAA")
            self.assertEqual(zf.read("b.txt"), b"BBBB")

    def test_bulk_download_includes_folder_descendants(self):
        folder = File.objects.create(
            owner=self.user,
            name="Docs",
            node_type=File.NodeType.FOLDER,
        )
        child = File(
            owner=self.user,
            name="inside.txt",
            parent=folder,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        child.content = ContentFile(b"inside-content", name="inside.txt")
        child.size = 14
        child.save()

        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(folder.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        with self._read_zip(resp) as zf:
            names = zf.namelist()
            self.assertIn("Docs/inside.txt", names)
            self.assertEqual(zf.read("Docs/inside.txt"), b"inside-content")

    def test_bulk_download_rejects_empty_list(self):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": []},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def _create_files(self, count):
        files = [
            File(
                owner=self.user,
                name=f"f{i:03}.txt",
                node_type=File.NodeType.FILE,
                mime_type="text/plain",
            )
            for i in range(count)
        ]
        for f in files:
            f.content = ContentFile(b"x", name=f.name)
            f.size = 1
            f.save()
        return files

    def _download_all(self, files):
        return self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(f.uuid) for f in files]},
            format="json",
        )

    def test_bulk_download_accepts_a_selection_above_200(self):
        """One selection is one archive whatever its size: nothing about the
        count decides whether it downloads."""
        files = self._create_files(201)
        resp = self._download_all(files)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        with self._read_zip(resp) as zf:
            self.assertEqual(sorted(zf.namelist()), sorted(f.name for f in files))

    def test_a_selection_past_a_thousand_is_not_refused_for_its_size(self):
        # A batch can be sent in slices of a thousand, an archive cannot.
        unknown = [str(uuid.uuid4()) for _ in range(1001)]

        resp = self.client.post(
            "/api/v1/files/download", {"uuids": unknown}, format="json"
        )

        # Each one is named as unknown: the count itself refused nothing.
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(len(resp.json()["uuids"]), 1001)

    @override_settings(
        FILES_MALWARE_SCAN_ENABLED=True, FILES_MALWARE_ON_DETECTION="block"
    )
    def test_bulk_download_accepts_a_selection_past_the_parameter_limit(self):
        """The limit is lowered for the request, so sixty files stand in for
        the 32766 it takes in production."""
        files = self._create_files(60)
        infected = files[0]
        FileScan.objects.create(
            file=infected,
            status=FileScan.Status.INFECTED,
            scanned_at="2026-08-30T12:00:00Z",
        )
        with sqlite_parameter_limit(40):
            resp = self._download_all(files)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        with self._read_zip(resp) as zf:
            self.assertEqual(sorted(zf.namelist()), sorted(f.name for f in files[1:]))

    def test_bulk_download_refuses_a_repeated_uuid(self):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid), str(self.file_a.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("uuids", resp.json())

    def test_bulk_download_rejects_a_malformed_uuid(self):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid), "not-a-uuid"]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("uuids", resp.json())

    def _download_with(self, stranger):
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid), str(stranger)]},
            format="json",
        )
        # The refusal quotes the uuid it was sent, the one thing that may differ.
        return resp.status_code, resp.content.replace(str(stranger).encode(), b"<uuid>")

    def test_bulk_download_refuses_an_unknown_uuid_naming_it(self):
        ghost = "00000000-0000-0000-0000-000000000000"
        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid), ghost]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        (message,) = resp.json()["uuids"]
        self.assertIn(ghost, message)

    def test_a_file_out_of_reach_is_refused_like_an_unknown_one(self):
        other = User.objects.create_user(username="bulkother", password="pass")
        theirs = File.objects.create(
            owner=other, name="theirs.txt", node_type=File.NodeType.FILE
        )
        hidden = self._download_with(theirs.uuid)
        self.assertEqual(hidden[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(hidden, self._download_with(uuid.uuid4()))

    def test_a_trashed_file_is_refused_like_an_unknown_one(self):
        self.file_b.deleted_at = timezone.now()
        self.file_b.save(update_fields=["deleted_at"])
        trashed = self._download_with(self.file_b.uuid)
        self.assertEqual(trashed[0], status.HTTP_400_BAD_REQUEST)
        self.assertEqual(trashed, self._download_with(uuid.uuid4()))

    def test_bulk_download_response_is_streaming(self):
        """Regression guard: a buffered BytesIO impl would re-introduce OOM risk
        for large archives. The response must stream the ZIP."""
        from django.http import StreamingHttpResponse

        resp = self.client.post(
            "/api/v1/files/download",
            {"uuids": [str(self.file_a.uuid)]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsInstance(resp, StreamingHttpResponse)
        # Also assert the same for the single-folder /download path
        folder = File.objects.create(
            owner=self.user,
            name="Stream",
            node_type=File.NodeType.FOLDER,
        )
        child = File(
            owner=self.user,
            name="c.txt",
            parent=folder,
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        child.content = ContentFile(b"streamed", name="c.txt")
        child.size = 8
        child.save()
        resp = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIsInstance(resp, StreamingHttpResponse)
