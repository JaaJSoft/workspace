from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShareLink
from workspace.files.services.thumbnails.generation import get_thumbnail_path

User = get_user_model()


class SharedFolderReadTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com", password="pass123"
        )
        self.root = File.objects.create(
            owner=self.owner, name="Shared", node_type=File.NodeType.FOLDER
        )
        self.sub = File.objects.create(
            owner=self.owner,
            name="Sub",
            node_type=File.NodeType.FOLDER,
            parent=self.root,
        )
        self.doc = File.objects.create(
            owner=self.owner,
            name="in.txt",
            node_type=File.NodeType.FILE,
            parent=self.sub,
            mime_type="text/plain",
            category="text",
            size=5,
            content=ContentFile(b"hello", name="in.txt"),
        )
        self.outside = File.objects.create(
            owner=self.owner, name="out.txt", node_type=File.NodeType.FILE
        )
        self.read_link = FileShareLink.objects.create(
            file=self.root, created_by=self.owner, mode=FileShareLink.Mode.READ
        )
        self.drop_link = FileShareLink.objects.create(
            file=self.root, created_by=self.owner, mode=FileShareLink.Mode.DROP
        )

    def test_meta_describes_a_folder_link(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.read_link.token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["node_type"], "folder")
        self.assertEqual(resp.data["mode"], "read")
        self.assertTrue(resp.data["allows_read"])
        self.assertFalse(resp.data["allows_upload"])
        self.assertEqual(resp.data["name"], "Shared")

    def test_meta_of_a_drop_link_says_nothing_about_contents(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.drop_link.token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["name"], "Shared")
        self.assertTrue(resp.data["allows_upload"])
        self.assertNotIn("child_count", resp.data)
        for withheld in ("size", "mime_type", "category"):
            self.assertIsNone(resp.data[withheld])
        self.assertIs(resp.data["is_viewable"], False)
        self.assertIsNotNone(resp.data["max_file_bytes"])

    def test_download_reaches_a_descendant(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/download",
            {"file": str(self.doc.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(resp.streaming_content), b"hello")

    def test_download_refuses_a_file_outside_the_subtree(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/download",
            {"file": str(self.outside.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_download_is_refused_on_a_drop_link(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.drop_link.token}/download",
            {"file": str(self.doc.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_reading_a_folder_root_directly_is_refused(self):
        """A folder has no content: the content endpoint must not 500 on it."""
        resp = self.client.get(f"/api/v1/files/shared/{self.read_link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_content_is_refused_on_a_drop_link(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.drop_link.token}/content",
            {"file": str(self.doc.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_content_refuses_a_file_outside_the_subtree(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/content",
            {"file": str(self.outside.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_download_outside_the_subtree_does_not_record_a_view(self):
        self.read_link.refresh_from_db()
        self.assertEqual(self.read_link.view_count, 0)
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/download",
            {"file": str(self.outside.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.read_link.refresh_from_db()
        self.assertEqual(self.read_link.view_count, 0)

    def test_download_of_a_real_descendant_records_a_view(self):
        self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/download",
            {"file": str(self.doc.uuid)},
        )
        self.read_link.refresh_from_db()
        self.assertEqual(self.read_link.view_count, 1)

    def test_thumbnail_is_refused_on_a_drop_link(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.drop_link.token}/thumbnail")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_thumbnail_refuses_a_file_outside_the_subtree(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/thumbnail",
            {"file": str(self.outside.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_thumbnail_serves_the_blob_and_records_a_view(self):
        self.doc.has_thumbnail = True
        self.doc.save(update_fields=["has_thumbnail"])
        default_storage.save(
            get_thumbnail_path(self.doc.uuid), ContentFile(b"webp-bytes")
        )
        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/thumbnail",
            {"file": str(self.doc.uuid)},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "image/webp")
        self.read_link.refresh_from_db()
        self.assertEqual(self.read_link.view_count, 1)

    def _unlock(self):
        from django.contrib.auth.hashers import make_password

        self.read_link.password = make_password("secret")
        self.read_link.save(update_fields=["password"])
        self.client.post(
            f"/api/v1/files/shared/{self.read_link.token}/verify",
            {"password": "secret"},
            format="json",
        )

    def test_an_unlocked_thumbnail_stays_out_of_shared_caches(self):
        self._unlock()
        self.doc.has_thumbnail = True
        self.doc.save(update_fields=["has_thumbnail"])
        default_storage.save(
            get_thumbnail_path(self.doc.uuid), ContentFile(b"webp-bytes")
        )

        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/thumbnail",
            {"file": str(self.doc.uuid)},
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("private", resp["Cache-Control"])
        self.assertNotIn("public", resp["Cache-Control"])
        self.assertIn("Cookie", resp["Vary"])

    def test_unlocked_content_stays_out_of_shared_caches(self):
        self._unlock()

        resp = self.client.get(
            f"/api/v1/files/shared/{self.read_link.token}/content",
            {"file": str(self.doc.uuid)},
        )
        b"".join(resp.streaming_content)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("private", resp["Cache-Control"])
        self.assertIn("Cookie", resp["Vary"])
