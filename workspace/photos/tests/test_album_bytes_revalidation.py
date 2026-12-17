"""A photo of an album the browser already holds is not sent again."""

from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import FileResponse

from workspace.files.models import File
from workspace.files.services.thumbnails.generation import get_thumbnail_path
from workspace.photos.services.albums import create_album
from workspace.photos.views import album_files

from .test_album_api import API, AlbumApiTestCase


class AlbumBytesRevalidationTests(AlbumApiTestCase):
    def setUp(self):
        super().setUp()
        self.album = create_album(self.user, "Summer", files=[self.a])
        self.item = f"{API}/{self.album.uuid}/items/{self.a.pk}"

    def _consume(self, response):
        if response.streaming:
            b"".join(response.streaming_content)
        return response

    def test_a_photo_the_browser_holds_is_not_sent_again(self):
        """It used to go out as private, no-cache with no validator: the
        browser asked every time and got the whole original back."""
        first = self._consume(self.client.get(f"{self.item}/content"))
        self.assertTrue(first.has_header("ETag"))

        with mock.patch.object(
            album_files, "serve_with_ranges", wraps=album_files.serve_with_ranges
        ) as served:
            again = self.client.get(
                f"{self.item}/content", HTTP_IF_NONE_MATCH=first["ETag"]
            )

        self.assertEqual(again.status_code, 304)
        served.assert_not_called()

    def test_a_thumbnail_the_browser_holds_is_not_sent_again(self):
        File.objects.filter(pk=self.a.pk).update(has_thumbnail=True)
        path = get_thumbnail_path(self.a.uuid)
        default_storage.save(path, ContentFile(b"webp"))
        self.addCleanup(default_storage.delete, path)
        first = self._consume(self.client.get(f"{self.item}/thumbnail"))

        with mock.patch.object(
            album_files, "FileResponse", wraps=FileResponse
        ) as opened:
            again = self.client.get(
                f"{self.item}/thumbnail", HTTP_IF_NONE_MATCH=first["ETag"]
            )

        self.assertEqual(again.status_code, 304)
        opened.assert_not_called()

    def test_a_thumbnail_drawn_again_is_sent_again(self):
        File.objects.filter(pk=self.a.pk).update(has_thumbnail=True)
        path = get_thumbnail_path(self.a.uuid)
        default_storage.save(path, ContentFile(b"webp"))
        self.addCleanup(default_storage.delete, path)
        first = self._consume(self.client.get(f"{self.item}/thumbnail"))
        # An edit or new bytes: the revision moves with what is drawn.
        File.objects.filter(pk=self.a.pk).update(thumbnail_revision=7)

        again = self._consume(
            self.client.get(f"{self.item}/thumbnail", HTTP_IF_NONE_MATCH=first["ETag"])
        )

        self.assertEqual(again.status_code, 200)
