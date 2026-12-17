"""What a browser may keep of the file browser and of a file's bytes."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import FileResponse
from django.test import TestCase
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShareLink
from workspace.files.services.content_writes import update_content
from workspace.files.services.thumbnails.generation import get_thumbnail_path
from workspace.files.templatetags.file_filters import thumbnail_url
from workspace.files.views import content as content_views
from workspace.files.views import share_links as share_link_views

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

    def test_a_304_carries_the_tag_as_the_client_holds_it(self):
        """A compressible file went out compressed, under W/ and its tag: the
        304 that stands for that 200 repeats it as it was sent."""
        for held in (f"W/{self.etag}", self.etag):
            with self.subTest(held=held):
                response = self.client.get(
                    f"/api/v1/files/{self.file.uuid}/content", HTTP_IF_NONE_MATCH=held
                )

                self.assertEqual(response.status_code, 304)
                self.assertEqual(response["ETag"], held)

    def test_a_304_names_no_type(self):
        """A cache lays the headers of a 304 over the response it stored: a
        type there would relabel the bytes it holds."""
        response = self.client.get(
            f"/api/v1/files/{self.file.uuid}/content", HTTP_IF_NONE_MATCH=self.etag
        )

        self.assertEqual(response.status_code, 304)
        self.assertFalse(response.has_header("Content-Type"))

    def test_another_version_is_sent_again(self):
        response, opened = self._revalidate("content", 'W/"another-version"')
        self.assertEqual(response.status_code, 200)
        opened.assert_called_once()


def _consume(response):
    if response.streaming:
        b"".join(response.streaming_content)
    return response


class ThumbnailVersionTests(APITestCase):
    """A thumbnail is cached for a day under its URL: a new drawing needs a new one."""

    def setUp(self):
        self.user = User.objects.create_user(username="thumbs", password="x")
        self.client.force_authenticate(user=self.user)
        self.file = File.objects.create(
            owner=self.user,
            name="photo.jpg",
            node_type=File.NodeType.FILE,
            mime_type="image/jpeg",
            has_thumbnail=True,
            content=ContentFile(b"first bytes", name="photo.jpg"),
        )
        self.thumb = get_thumbnail_path(self.file.uuid)
        default_storage.save(self.thumb, ContentFile(b"webp"))
        self.addCleanup(default_storage.delete, self.thumb)

    def _redrawn(self):
        """The row once the thumbnail of what it holds now is drawn."""
        File.objects.filter(pk=self.file.pk).update(has_thumbnail=True)
        return File.objects.get(pk=self.file.pk)

    def test_new_bytes_give_the_thumbnail_a_new_url(self):
        """The grid's URL only followed the edit: a replaced photo kept its
        previous thumbnail for a day."""
        before = thumbnail_url(self.file)

        update_content(self.file, ContentFile(b"other bytes", name="photo.jpg"))

        self.assertNotEqual(thumbnail_url(self._redrawn()), before)

    def test_the_tag_of_a_thumbnail_follows_its_drawing(self):
        url = f"/api/v1/files/{self.file.uuid}/thumbnail"
        first = _consume(self.client.get(url))
        # An edit redraws the thumbnail and leaves the bytes, and their date, alone.
        File.objects.filter(pk=self.file.pk).update(thumbnail_revision=3)

        again = _consume(self.client.get(url, HTTP_IF_NONE_MATCH=first["ETag"]))

        self.assertEqual(again.status_code, 200)


class SharedLinkRevalidationTests(APITestCase):
    """Bytes read through a public link carry a validator, like the app's own."""

    def setUp(self):
        self.user = User.objects.create_user(username="sharer", password="x")
        self.file = File.objects.create(
            owner=self.user,
            name="notes.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            size=5,
            has_thumbnail=True,
            content=ContentFile(b"hello", name="notes.txt"),
        )
        self.link = FileShareLink.objects.create(file=self.file, created_by=self.user)
        self.thumb = get_thumbnail_path(self.file.uuid)
        default_storage.save(self.thumb, ContentFile(b"webp"))
        self.addCleanup(default_storage.delete, self.thumb)

    def _url(self, endpoint):
        return f"/api/v1/files/shared/{self.link.token}/{endpoint}"

    def test_content_the_visitor_holds_is_not_sent_again(self):
        first = _consume(self.client.get(self._url("content")))
        self.assertTrue(first.has_header("ETag"))

        with mock.patch.object(
            share_link_views,
            "serve_with_ranges",
            wraps=share_link_views.serve_with_ranges,
        ) as served:
            again = self.client.get(
                self._url("content"), HTTP_IF_NONE_MATCH=first["ETag"]
            )

        self.assertEqual(again.status_code, 304)
        served.assert_not_called()

    def test_a_thumbnail_the_visitor_holds_is_not_sent_again(self):
        first = _consume(self.client.get(self._url("thumbnail")))
        self.assertEqual(first["Cache-Control"], "public, max-age=3600")

        with mock.patch.object(
            share_link_views, "FileResponse", wraps=FileResponse
        ) as opened:
            again = self.client.get(
                self._url("thumbnail"), HTTP_IF_NONE_MATCH=first["ETag"]
            )

        self.assertEqual(again.status_code, 304)
        self.assertEqual(again["Cache-Control"], "public, max-age=3600")
        opened.assert_not_called()
