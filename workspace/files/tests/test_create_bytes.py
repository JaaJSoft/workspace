"""``POST /api/v1/files`` with bytes: they travel in a part named ``file``."""

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from workspace.files.models import File

User = get_user_model()


class CreateWithBytesTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.client.force_authenticate(self.alice)

    def create(self, **parts):
        body = {"name": "report.txt", "node_type": "file", **parts}
        return self.client.post("/api/v1/files", body, format="multipart")

    def test_the_bytes_of_the_file_part_are_stored(self):
        response = self.create(file=SimpleUploadedFile("report.txt", b"quarterly"))

        self.assertEqual(response.status_code, 201, response.content)
        created = File.objects.get(pk=response.json()["uuid"])
        with created.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"quarterly")

    def test_bytes_under_another_name_are_refused_rather_than_dropped(self):
        # Ignored like any unknown field, they would leave an empty file
        # behind a 201: the caller would never learn its bytes were lost.
        response = self.create(content=SimpleUploadedFile("report.txt", b"quarterly"))

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(list(response.json()), ["content"])
        self.assertFalse(File.objects.filter(name="report.txt").exists())
