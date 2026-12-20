import io
import uuid
import zipfile
from datetime import UTC, timedelta

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils import timezone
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


class SharedFolderArchiveTests(SharedFolderReadTests):
    """``GET .../download`` on a folder: a ZIP of every file below it, behind
    the same gates as a file's bytes."""

    def archive(self, token, **params):
        resp = self.client.get(f"/api/v1/files/shared/{token}/download", params)
        if resp.status_code != status.HTTP_200_OK:
            return resp, None
        with zipfile.ZipFile(io.BytesIO(b"".join(resp.streaming_content))) as archive:
            names = sorted(archive.namelist())
        return resp, names

    def test_the_link_folder_comes_whole_with_its_subfolders(self):
        File.objects.create(
            owner=self.owner,
            name="top.txt",
            node_type=File.NodeType.FILE,
            parent=self.root,
            size=3,
            content=ContentFile(b"top", name="top.txt"),
        )

        resp, names = self.archive(self.read_link.token)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "application/zip")
        self.assertIn('filename="Shared.zip"', resp["Content-Disposition"])
        self.assertEqual(names, ["Sub/in.txt", "top.txt"])

    def test_a_subfolder_comes_alone(self):
        resp, names = self.archive(self.read_link.token, file=str(self.sub.uuid))

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('filename="Sub.zip"', resp["Content-Disposition"])
        self.assertEqual(names, ["in.txt"])

    def test_a_folder_named_outside_latin_1_keeps_its_name(self):
        self.sub.name = "旅行"
        self.sub.save(update_fields=["name"])

        resp, names = self.archive(self.read_link.token, file=str(self.sub.uuid))

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp["Content-Disposition"],
            "attachment; filename*=utf-8''%E6%97%85%E8%A1%8C.zip",
        )

    def test_a_folder_outside_the_link_answers_like_an_unknown_one(self):
        elsewhere = File.objects.create(
            owner=self.owner, name="Elsewhere", node_type=File.NodeType.FOLDER
        )

        hidden, _ = self.archive(self.read_link.token, file=str(elsewhere.uuid))
        absent, _ = self.archive(self.read_link.token, file=str(uuid.uuid4()))

        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_a_drop_link_gives_no_archive(self):
        resp, _ = self.archive(self.drop_link.token)

        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_locked_link_gives_no_archive_until_unlocked(self):
        from django.contrib.auth.hashers import make_password

        self.read_link.password = make_password("secret")
        self.read_link.save(update_fields=["password"])
        locked, _ = self.archive(self.read_link.token)
        self.assertNotEqual(locked.status_code, status.HTTP_200_OK)

        self._unlock()
        unlocked, names = self.archive(self.read_link.token)
        self.assertEqual(unlocked.status_code, status.HTTP_200_OK)
        self.assertEqual(names, ["Sub/in.txt"])
        self.assertIn("private", unlocked["Cache-Control"])

    def test_an_archive_records_a_view(self):
        self.archive(self.read_link.token)

        self.read_link.refresh_from_db()
        self.assertEqual(self.read_link.view_count, 1)


class SharedLinkExpiryMetaTests(SharedFolderReadTests):
    def test_meta_says_when_the_link_stops_opening(self):
        self.read_link.expires_at = timezone.now() + timedelta(days=3)
        self.read_link.save(update_fields=["expires_at"])

        resp = self.client.get(f"/api/v1/files/shared/{self.read_link.token}")

        self.assertEqual(
            resp.json()["expires_at"],
            self.read_link.expires_at.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
        )

    def test_a_link_without_expiry_says_null(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.read_link.token}")

        self.assertIsNone(resp.json()["expires_at"])
