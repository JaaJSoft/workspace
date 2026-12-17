"""What a browser may keep of the file browser and of a file's bytes."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.http import FileResponse
from django.test import TestCase
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.files.views import content as content_views

User = get_user_model()

ALPINE = {"HTTP_X_ALPINE_REQUEST": "true"}


class BrowserFragmentVaryTests(TestCase):
    """The browser and the part alpine-ajax swaps in are served at one URL."""

    def setUp(self):
        self.user = User.objects.create_user(username="vary", password="x")
        self.client.force_login(self.user)
        self.folder = File.objects.create(
            owner=self.user, name="Archive", node_type=File.NodeType.FOLDER
        )

    def test_the_page_and_its_fragment_vary_on_the_alpine_request(self):
        """Back and forward reuse what the browser stored under the URL
        without revalidating it: the last swap, shown as the page, unless
        the stored response says it depended on the header."""
        url = f"/files/{self.folder.uuid}"
        page = self.client.get(url)
        fragment = self.client.get(url, **ALPINE)

        self.assertContains(page, "<html")
        self.assertNotContains(fragment, "<html")
        for response in (page, fragment):
            self.assertIn("X-Alpine-Request", response["Vary"])


class ContentRevalidationTests(APITestCase):
    """A version the browser holds is answered 304 before the blob is opened."""

    def setUp(self):
        self.user = User.objects.create_user(username="revalidate", password="x")
        self.client.force_authenticate(user=self.user)
        self.file = File.objects.create(
            owner=self.user,
            name="notes.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            size=5,
            content=ContentFile(b"hello", name="notes.txt"),
        )
        self.etag = f'"{self.file.version_tag()}"'

    def _revalidate(self, endpoint, held):
        with mock.patch.object(
            content_views, "FileResponse", wraps=FileResponse
        ) as opened:
            response = self.client.get(
                f"/api/v1/files/{self.file.uuid}/{endpoint}",
                HTTP_IF_NONE_MATCH=held,
            )
        return response, opened

    def test_the_weak_form_of_the_tag_is_not_modified(self):
        """A compressible body goes out compressed, under W/ and the tag,
        and the browser sends it back that way."""
        for endpoint in ("content", "download"):
            with self.subTest(endpoint=endpoint):
                response, opened = self._revalidate(endpoint, f"W/{self.etag}")
                self.assertEqual(response.status_code, 304)
                opened.assert_not_called()

    def test_the_tag_among_others_is_not_modified(self):
        response, opened = self._revalidate("content", f'"stale", {self.etag}')
        self.assertEqual(response.status_code, 304)
        opened.assert_not_called()

    def test_any_version_is_not_answered_for_a_file_without_bytes(self):
        """A row can stand before its bytes do (a WebDAV upload in progress):
        ``*`` asks whether a representation exists, and there is none."""
        empty = File.objects.create(
            owner=self.user,
            name="uploading.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        response = self.client.get(
            f"/api/v1/files/{empty.uuid}/download", HTTP_IF_NONE_MATCH="*"
        )
        self.assertEqual(response.status_code, 404)

    def test_another_version_is_sent_again(self):
        response, opened = self._revalidate("content", 'W/"another-version"')
        self.assertEqual(response.status_code, 200)
        opened.assert_called_once()
