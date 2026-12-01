from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare

User = get_user_model()

FAKE_PNG = b"\x89PNG\r\n\x1a\nfakedata"
EDITED_PNG = b"\x89PNG\r\n\x1a\nedited"


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditEndpointTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="aiedit", password="pw")
        self.client.force_authenticate(self.user)
        self.file = File.objects.create(
            owner=self.user,
            name="photo.png",
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            type="png",
            category="image",
        )
        self.file.content.save("photo.png", ContentFile(FAKE_PNG))

    def _edit(self, **fields):
        return self.client.post(
            f"/api/v1/files/{self.file.uuid}/ai-edit", fields, format="multipart"
        )

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_edit_from_original(self, mock_edit):
        """Without a `file` part the stored image is what gets edited."""
        mock_edit.return_value = EDITED_PNG
        resp = self._edit(prompt="make it blue", size="1024x1024")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Content-Type"], "image/png")
        self.assertEqual(resp.content, EDITED_PNG)
        mock_edit.assert_called_once_with(FAKE_PNG, "make it blue", "1024x1024")

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_edit_from_a_previous_result(self, mock_edit):
        """Refining: the `file` part replaces the stored image as the source."""
        mock_edit.return_value = EDITED_PNG
        previous = FAKE_PNG + b"-previous-edit"
        resp = self._edit(
            prompt="add a hat",
            file=SimpleUploadedFile("edit.png", previous, content_type="image/png"),
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(mock_edit.call_args[0][0], previous)

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_a_previous_result_past_the_limit_is_refused_unread(self, mock_edit):
        # The part is read whole into memory before it reaches the provider.
        with patch("workspace.files.serializers.MAX_EDIT_SOURCE_BYTES", 16):
            resp = self._edit(
                prompt="add a hat",
                file=SimpleUploadedFile(
                    "edit.png", b"x" * 17, content_type="image/png"
                ),
            )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.json()), ["file"])
        mock_edit.assert_not_called()

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_a_stored_image_past_the_limit_is_refused_unread(self, mock_edit):
        File.objects.filter(pk=self.file.pk).update(size=len(FAKE_PNG))
        with patch("workspace.ai.services.image.MAX_EDIT_SOURCE_BYTES", 4):
            resp = self._edit(prompt="make it blue")

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("detail", resp.json())
        mock_edit.assert_not_called()

    def test_edit_missing_prompt(self):
        resp = self._edit(prompt="")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("prompt", resp.json())

    def test_edit_refuses_an_unknown_size(self):
        resp = self._edit(prompt="make it red", size="12x12")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("size", resp.json())

    def test_edit_not_owner(self):
        other = User.objects.create_user(username="other", password="pw")
        self.client.force_authenticate(other)
        resp = self._edit(prompt="make it red")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_someone_the_image_is_shared_with_cannot_spend_the_budget(self, mock_edit):
        other = User.objects.create_user(username="other", password="pw")
        FileShare.objects.create(
            file=self.file,
            shared_by=self.user,
            shared_with=other,
            permission=FileShare.Permission.READ_WRITE,
        )
        self.client.force_authenticate(other)
        resp = self._edit(prompt="make it red")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        mock_edit.assert_not_called()

    @patch("workspace.ai.services.image.ai_edit_image")
    def test_only_an_image_is_edited(self, mock_edit):
        File.objects.filter(pk=self.file.pk).update(category="document")
        resp = self._edit(prompt="make it red")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("detail", resp.json())
        mock_edit.assert_not_called()

    @override_settings(AI_IMAGE_MODEL="")
    def test_edit_ai_not_configured(self):
        resp = self._edit(prompt="make it red")
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertIn("detail", resp.json())

    @patch(
        "workspace.ai.services.image.ai_edit_image",
        side_effect=RuntimeError("API down"),
    )
    def test_edit_ai_error(self, mock_edit):
        resp = self._edit(prompt="make it red")
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(set(resp.json()), {"detail"})
        self.assertNotIn("API down", resp.json()["detail"])

    @patch(
        "workspace.ai.services.image.ai_edit_image",
        side_effect=ValueError("refused"),
    )
    def test_a_prompt_the_model_refuses_is_a_validation_error(self, mock_edit):
        resp = self._edit(prompt="something it will not draw")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("prompt", resp.json())
