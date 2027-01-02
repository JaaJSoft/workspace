"""The office viewer end to end: viewer resolution to rendered editor frame."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspace.files.models import File
from workspace.files.services import tree

User = get_user_model()

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# An empty ZIP archive (a bare end-of-central-directory record). A docx is a
# zip container, so detection lands on the archive group rather than text -
# which is what decides the without-WOPI fallback behaviour.
EMPTY_ZIP = b"PK\x05\x06" + b"\x00" * 18


@override_settings(WOPI_DISCOVERY_URL="https://editor/hosting/discovery")
class OfficeViewerRenderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="office_user", email="office@test.com", password="pw"
        )
        self.client.force_login(self.user)
        self.file = tree.create_file(
            owner=self.user,
            name="report.docx",
            content=SimpleUploadedFile(
                "report.docx", EMPTY_ZIP, content_type=DOCX_MIME
            ),
            acting_user=self.user,
        )

    def _view(self):
        return self.client.get(
            reverse("files_ui:view_file", kwargs={"uuid": self.file.uuid}),
            HTTP_X_ALPINE_REQUEST="true",
        )

    def test_renders_the_editor_frame_with_a_token(self):
        with patch(
            "workspace.files.services.wopi.discovery.get_action_url",
            return_value="https://editor/browser/abc/cool.html?",
        ) as mock_action:
            resp = self._view()
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("access_token", html)
        self.assertIn("WOPISrc=", html)
        # Owner can write, so the edit action is requested.
        mock_action.assert_called_once_with("docx", "edit")

    def test_a_document_locked_by_someone_else_is_marked_locked(self):
        """The marker is what has the page load it again once the lock may be
        gone; a document open for editing must not carry it."""
        with patch(
            "workspace.files.services.wopi.discovery.get_action_url",
            return_value="https://editor/browser/abc/cool.html?",
        ) as mock_action:
            self.assertNotContains(self._view(), "data-viewer-locked")

            now = timezone.now()
            File.objects.filter(pk=self.file.pk).update(
                locked_by=User.objects.create_user(username="bob", password="pw"),
                locked_at=now,
                lock_expires_at=now + timedelta(minutes=5),
            )
            self.assertContains(self._view(), "data-viewer-locked")

        mock_action.assert_called_with("docx", "view")

    def test_office_file_is_viewable_in_the_api(self):
        self.file.refresh_from_db()
        self.assertTrue(self.file.is_viewable())

    def test_view_only_format_falls_back_to_read_only(self):
        """A format the editor can only view opens read-only for an editor,
        instead of hitting the unavailable fallback."""

        def action_url(ext, action):
            return "https://editor/browser/abc/cool.html?" if action == "view" else None

        with patch(
            "workspace.files.services.wopi.discovery.get_action_url",
            side_effect=action_url,
        ) as mock_action:
            resp = self._view()
        self.assertEqual(resp.status_code, 200)
        self.assertIn("access_token", resp.content.decode())
        mock_action.assert_any_call("docx", "edit")
        mock_action.assert_any_call("docx", "view")

    def test_unreachable_editor_degrades_to_download(self):
        with patch(
            "workspace.files.services.wopi.discovery.get_action_url",
            return_value=None,
        ):
            resp = self._view()
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("Preview unavailable", html)
        self.assertIn(f"/api/v1/files/{self.file.uuid}/download", html)

    @override_settings(WOPI_DISCOVERY_URL="")
    def test_without_an_editor_the_file_is_not_viewable(self):
        self.file.refresh_from_db()
        self.assertFalse(self.file.is_viewable())
        resp = self._view()
        self.assertEqual(resp.status_code, 400)
        self.assertIn("No viewer available", resp.content.decode())
