"""The name a file is served under, in its Content-Disposition header.

File.name accepts any printable character: double quotes and CR/LF must not
close the parameter or the header, and a name outside Latin-1 must reach the
browser intact rather than as a MIME-encoded header it cannot read.
"""

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from rest_framework.test import APITestCase

from workspace.files.models import File

User = get_user_model()


class ContentDispositionSanitizationTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="disp-user", email="disp@example.com", password="pass123"
        )
        self.client.force_authenticate(user=self.user)

    def _make_file(self, name, payload=b"data", mime="text/plain"):
        f = File(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type=mime,
        )
        f.content = ContentFile(payload, name="blob.bin")
        f.size = len(payload)
        f.save()
        return f

    def assert_safe_disposition(self, header_value):
        # No raw CR/LF -> no response-splitting.
        self.assertNotIn("\r", header_value)
        self.assertNotIn("\n", header_value)
        if 'filename="' not in header_value:
            # The percent-encoded form, which holds no quote at all.
            self.assertIn("filename*=utf-8''", header_value)
            self.assertNotIn('"', header_value)
            return
        # Every quote inside the quoted-string is backslash-escaped.
        inner = header_value.split('filename="', 1)[1].rsplit('"', 1)[0]
        for i, char in enumerate(inner):
            if char == '"':
                self.assertGreater(i, 0)
                self.assertEqual(inner[i - 1], "\\")

    def test_content_range_response_sanitizes_filename(self):
        f = self._make_file(
            'clip";evil\r\nX-Injected: yes.mp4', payload=b"A" * 64, mime="video/mp4"
        )
        resp = self.client.get(
            f"/api/v1/files/{f.uuid}/content", HTTP_RANGE="bytes=0-7"
        )
        self.assertEqual(resp.status_code, 206)
        self.assert_safe_disposition(resp["Content-Disposition"])
        # And the injected header MUST NOT appear as its own header.
        self.assertNotIn("X-Injected", resp)

    def test_content_text_response_sanitizes_filename(self):
        f = self._make_file(
            'note";\r\nX-Injected: yes.txt', payload=b"hello", mime="text/plain"
        )
        resp = self.client.get(f"/api/v1/files/{f.uuid}/content")
        self.assertEqual(resp.status_code, 200)
        self.assert_safe_disposition(resp["Content-Disposition"])
        self.assertNotIn("X-Injected", resp)

    def test_content_binary_response_sanitizes_filename(self):
        f = self._make_file(
            'blob";\r\nX-Injected: yes.bin',
            payload=b"\x00\x01\x02",
            mime="application/octet-stream",
        )
        resp = self.client.get(f"/api/v1/files/{f.uuid}/content")
        self.assertEqual(resp.status_code, 200)
        self.assert_safe_disposition(resp["Content-Disposition"])
        self.assertNotIn("X-Injected", resp)

    def test_folder_zip_download_sanitizes_filename(self):
        # Folder name with header-injection chars. The child is saved under a
        # safe folder name first (so the FieldFile storage path is valid on
        # all platforms), then the folder name is rewritten via a direct DB
        # update that bypasses save() - this models a name introduced before
        # any future tightening and avoids touching the filesystem path.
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
        File.objects.filter(pk=folder.pk).update(name='Reports";\r\nX-Injected: yes')

        resp = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(resp.status_code, 200)
        self.assert_safe_disposition(resp["Content-Disposition"])
        self.assertNotIn("X-Injected", resp)


class NamesOutsideLatin1Tests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="kana", password="pass123")
        self.client.force_authenticate(user=self.user)

    def _make_file(self, name, mime, parent=None):
        f = File(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type=mime,
            parent=parent,
        )
        f.content = ContentFile(b"data", name="blob.bin")
        f.size = 4
        f.save()
        return f

    def test_content_to_view(self):
        f = self._make_file("旅行.pdf", "application/pdf")
        for range_header in ({}, {"HTTP_RANGE": "bytes=0-1"}):
            with self.subTest(range=bool(range_header)):
                resp = self.client.get(
                    f"/api/v1/files/{f.uuid}/content", **range_header
                )
                self.assertEqual(
                    resp["Content-Disposition"],
                    "inline; filename*=utf-8''%E6%97%85%E8%A1%8C.pdf",
                )

    def test_content_that_would_run_as_a_page(self):
        f = self._make_file("旅行.html", "text/html")
        resp = self.client.get(f"/api/v1/files/{f.uuid}/content")
        self.assertEqual(
            resp["Content-Disposition"],
            "attachment; filename*=utf-8''%E6%97%85%E8%A1%8C.html",
        )

    def test_download_of_a_file(self):
        f = self._make_file("旅行.pdf", "application/pdf")
        resp = self.client.get(f"/api/v1/files/{f.uuid}/download")
        self.assertEqual(
            resp["Content-Disposition"],
            "attachment; filename*=utf-8''%E6%97%85%E8%A1%8C.pdf",
        )

    def test_download_of_a_folder(self):
        folder = File.objects.create(
            owner=self.user, name="旅行", node_type=File.NodeType.FOLDER
        )
        self._make_file("data.txt", "text/plain", parent=folder)
        resp = self.client.get(f"/api/v1/files/{folder.uuid}/download")
        self.assertEqual(
            resp["Content-Disposition"],
            "attachment; filename*=utf-8''%E6%97%85%E8%A1%8C.zip",
        )
