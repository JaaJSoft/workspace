"""A text file that is not UTF-8 opens as the text it holds, and read-only.

What an editor saves is UTF-8 and replaces the whole file: a file opened as
anything but its own text would be lost to the first save.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from workspace.files.models import File, FileShare
from workspace.files.services import tree

User = get_user_model()

TEXT = "Prénom;Ville\nHélène;Besançon\n"
# Text and Markdown viewer.
NAMES = ("clients.csv", "clients.md")


class ViewerEncodingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="pw")
        self.client.force_login(self.user)

    def _open(self, name, payload):
        file = tree.create_file(
            owner=self.user,
            name=name,
            content=SimpleUploadedFile(name, payload, content_type="text/plain"),
            acting_user=self.user,
        )
        return file, self._view(file)

    def _view(self, file):
        response = self.client.get(
            reverse("files_ui:view_file", kwargs={"uuid": file.uuid}),
            HTTP_X_ALPINE_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        return response

    def test_a_file_in_another_encoding_shows_its_text_read_only(self):
        for name in NAMES:
            for codec, label in (("cp1252", "Windows-1252"), ("utf-16", "UTF-16")):
                with self.subTest(name=name, codec=codec):
                    _, response = self._open(f"{codec}-{name}", TEXT.encode(codec))
                    self.assertEqual(response.context["content"], TEXT)
                    self.assertFalse(response.context["can_edit"])
                    self.assertEqual(response.context["read_only_encoding"], label)

    def test_a_utf_8_file_is_edited(self):
        for name in NAMES:
            for codec in ("utf-8", "utf-8-sig"):
                with self.subTest(name=name, codec=codec):
                    _, response = self._open(f"{codec}-{name}", TEXT.encode(codec))
                    self.assertEqual(response.context["content"], TEXT)
                    self.assertTrue(response.context["can_edit"])
                    self.assertIsNone(response.context["read_only_encoding"])

    def test_an_empty_file_is_edited(self):
        for name in NAMES:
            with self.subTest(name=name):
                _, response = self._open(name, b"")
                self.assertEqual(response.context["content"], "")
                self.assertTrue(response.context["can_edit"])

    def test_bytes_that_are_no_text_open_no_editor(self):
        for name in NAMES:
            with self.subTest(name=name):
                file, _ = self._open(name, TEXT.encode())
                binary = ContentFile(b"\xff\x00\x81\x8d\x00\xfe" * 40)
                file.content.storage.replace(file.content.name, binary)
                response = self._view(file)
                self.assertNotContains(response, "initEditor()")
                self.assertContains(response, "data-viewer-unavailable")
                self.assertContains(response, f"/api/v1/files/{file.uuid}/content")

    def test_unlocking_a_file_somebody_locked_does_not_make_it_editable(self):
        # The lock banner's button hands the editor over once the lock is
        # taken, so a file nobody may edit here must not carry one.
        other = User.objects.create_user(username="other", password="pw")
        for name in NAMES:
            with self.subTest(name=name):
                file, _ = self._open(name, TEXT.encode("cp1252"))
                File.objects.filter(pk=file.pk).update(
                    locked_by=other,
                    locked_at=timezone.now(),
                    lock_expires_at=timezone.now() + timedelta(minutes=5),
                )
                response = self._view(file)
                self.assertFalse(response.context["can_edit"])
                self.assertIsNone(response.context["lock_info"])
                self.assertEqual(response.context["read_only_encoding"], "Windows-1252")

    def test_a_reader_who_could_not_edit_is_told_nothing(self):
        guest = User.objects.create_user(username="guest", password="pw")
        for name in NAMES:
            with self.subTest(name=name):
                file, _ = self._open(name, TEXT.encode("cp1252"))
                FileShare.objects.create(
                    file=file, shared_by=self.user, shared_with=guest
                )
                self.client.force_login(guest)
                response = self._view(file)
                self.client.force_login(self.user)
                self.assertEqual(response.context["content"], TEXT)
                self.assertIsNone(response.context["read_only_encoding"])
