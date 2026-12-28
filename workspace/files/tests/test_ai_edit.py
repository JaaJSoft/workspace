import io
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import pre_delete
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils import timezone
from PIL import Image, ImageCms
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.ai.models import AITask
from workspace.ai.services import image_edit_blobs
from workspace.ai.services.ai_task import claim_task
from workspace.ai.services.edit_prompts import PromptRefinementError
from workspace.ai.services.image import ImageGenerationError
from workspace.ai.tasks.housekeeping import purge_ai_tasks
from workspace.ai.tasks.images import image_edit
from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File, FileShare
from workspace.files.queries import FilePermission
from workspace.files.services.ai_edits import (
    PictureTooLarge,
    UnreadablePicture,
    uploaded_picture,
)
from workspace.files.tests.rasters import heic_bytes
from workspace.files.ui.viewers import ImageViewer
from workspace.users.services.settings import set_setting

User = get_user_model()

EDITED_PNG = b"\x89PNG\r\n\x1a\nedited"
RED = (200, 30, 30)
BLUE = (30, 30, 200)


def picture_bytes(size=(80, 60), color=RED, image_format="PNG", **options):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=image_format, **options)
    return buffer.getvalue()


def two_halves(size=(80, 60)):
    """Red on the left, blue on the right."""
    img = Image.new("RGB", size, RED)
    img.paste(BLUE, (size[0] // 2, 0, *size))
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def opened(data):
    return Image.open(io.BytesIO(data))


class PictureTests(SimpleTestCase):
    """What a model is sent of an image."""

    def _picture(self, data, **options):
        return uploaded_picture(io.BytesIO(data), **options)

    def test_a_small_picture_keeps_its_size(self):
        picture = self._picture(picture_bytes(size=(80, 60)))
        self.assertEqual((picture.width, picture.height), (80, 60))
        self.assertEqual(opened(picture.data).size, (80, 60))

    def test_a_large_picture_is_scaled_down(self):
        picture = self._picture(
            picture_bytes(size=(3000, 1500), image_format="JPEG"), max_side=1024
        )
        self.assertEqual((picture.width, picture.height), (1024, 512))

    def test_a_format_no_backend_reads_goes_out_as_png(self):
        self.assertEqual(opened(self._picture(heic_bytes()).data).format, "PNG")

    def test_the_orientation_is_applied_and_no_metadata_is_sent(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x010F] = "Maker"
        picture = self._picture(
            picture_bytes(size=(80, 60), image_format="JPEG", exif=exif)
        )
        self.assertEqual((picture.width, picture.height), (60, 80))
        self.assertEqual(dict(opened(picture.data).getexif()), {})

    def test_transparency_is_kept(self):
        buffer = io.BytesIO()
        Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(buffer, format="PNG")
        self.assertEqual(opened(self._picture(buffer.getvalue()).data).mode, "RGBA")

    def test_the_colour_profile_is_applied(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        with patch(
            "PIL.ImageCms.profileToProfile", wraps=ImageCms.profileToProfile
        ) as convert:
            picture = self._picture(picture_bytes(icc_profile=profile))
        convert.assert_called_once()
        self.assertNotIn("icc_profile", opened(picture.data).info)

    def test_a_broken_colour_profile_is_ignored(self):
        picture = self._picture(picture_bytes(icc_profile=b"not a profile"))
        self.assertEqual(opened(picture.data).getpixel((0, 0)), RED)

    def test_bytes_that_are_no_picture_are_refused(self):
        with self.assertRaises(UnreadablePicture):
            self._picture(b"\x89PNG\r\n\x1a\nfakedata")

    def test_too_many_pixels_are_refused(self):
        with (
            patch("workspace.files.services.ai_edits.DOWNLOAD_MAX_PIXELS", 100),
            self.assertRaises(PictureTooLarge),
        ):
            self._picture(picture_bytes(size=(80, 60)))


class AIEditCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="aiedit", password="pw")
        self.client.force_authenticate(self.user)
        self.file = self._image("photo.png", two_halves())

    def _image(self, name, data, file_type="png", **fields):
        file_obj = File.objects.create(
            owner=self.user,
            name=name,
            node_type=File.NodeType.FILE,
            mime_type="image/png",
            type=file_type,
            category="image",
            **fields,
        )
        file_obj.content.save(name, ContentFile(data))
        return file_obj

    def _post(self, path, **fields):
        return self.client.post(
            f"/api/v1/files/{self.file.uuid}/{path}", fields, format="multipart"
        )

    def _done(self, response):
        """The task an accepted request started, once its worker ran."""
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        read = self.client.get(f"/api/v1/ai/tasks/{response.json()['uuid']}")
        self.assertEqual(read.status_code, status.HTTP_200_OK)
        return read.json()


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditEndpointTests(AIEditCase):
    def setUp(self):
        super().setUp()
        patcher = patch(
            "workspace.ai.services.image.ai_edit_image", return_value=EDITED_PNG
        )
        self.edit = patcher.start()
        self.addCleanup(patcher.stop)

    def _edit(self, **fields):
        return self._post("ai-edit", **fields)

    def _picture_of(self, task):
        response = self.client.get(task["content_url"])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "image/png")
        return b"".join(response.streaming_content)

    def _sent(self):
        """The picture, the prompt and the size the image model was called with."""
        data, prompt, size = self.edit.call_args[0]
        return opened(data), prompt, size

    def test_edit_from_original(self):
        """Without a `file` part the stored image is what gets edited."""
        task = self._done(self._edit(prompt="make it blue", size="1024x1024"))
        self.assertEqual(task["status"], "completed")
        self.assertEqual(self._picture_of(task), EDITED_PNG)
        self.assertFalse(
            default_storage.exists(image_edit_blobs.source_name(task["uuid"]))
        )
        sent, prompt, size = self._sent()
        self.assertEqual(
            (sent.size, prompt, size), ((80, 60), "make it blue", "1024x1024")
        )

    def test_the_model_edits_the_image_as_it_shows(self):
        """Its crop and its rotation are kept beside the bytes."""
        File.objects.filter(pk=self.file.pk).update(
            image_edit={
                "rotation": 90,
                "crop": {"x": 0, "y": 0.5, "width": 1, "height": 0.5},
            }
        )
        self.assertEqual(self._done(self._edit(prompt="x"))["status"], "completed")
        sent, _prompt, _size = self._sent()
        self.assertEqual(sent.size, (60, 40))
        # Turned clockwise, the right half is at the bottom.
        self.assertEqual(sent.getpixel((30, 20)), BLUE)

    def test_the_size_follows_the_image_when_none_is_asked(self):
        for size, expected in (
            ((400, 400), "1024x1024"),
            ((640, 360), "1792x1024"),
            ((360, 640), "1024x1792"),
        ):
            with self.subTest(size=size):
                self.file = self._image(f"{size}.png", picture_bytes(size=size))
                self._edit(prompt="x")
                self.assertEqual(self._sent()[2], expected)

    def test_an_svg_is_drawn_for_the_model(self):
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20">'
            b'<rect width="40" height="20" fill="red"/></svg>'
        )
        self.file = self._image("logo.svg", svg, file_type="svg")
        self.assertEqual(self._done(self._edit(prompt="x"))["status"], "completed")
        self.assertEqual(self._sent()[0].format, "PNG")

    def test_edit_from_a_previous_result(self):
        """Refining: the `file` part replaces the stored image as the source."""
        previous = picture_bytes(size=(50, 50), color=BLUE)
        resp = self._edit(
            prompt="add a hat",
            file=SimpleUploadedFile("edit.png", previous, content_type="image/png"),
        )
        self.assertEqual(self._done(resp)["status"], "completed")
        self.assertEqual(self._sent()[0].size, (50, 50))

    def test_a_previous_result_that_is_no_picture_is_refused(self):
        resp = self._edit(prompt="x", file=SimpleUploadedFile("edit.png", b"nope"))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.json()), ["file"])
        self.edit.assert_not_called()

    def test_a_previous_result_past_the_limit_is_refused_unread(self):
        # Past Django's memory limit an upload is spooled, never decoded.
        with patch("workspace.files.serializers.MAX_EDIT_SOURCE_BYTES", 16):
            resp = self._edit(
                prompt="add a hat",
                file=SimpleUploadedFile(
                    "edit.png", b"x" * 17, content_type="image/png"
                ),
            )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.json()), ["file"])
        self.edit.assert_not_called()

    def test_a_stored_image_with_too_many_pixels_is_refused(self):
        with patch("workspace.files.services.ai_edits.DOWNLOAD_MAX_PIXELS", 100):
            resp = self._edit(prompt="make it blue")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.json(), {"detail": "This image is too large to edit."})
        self.edit.assert_not_called()

    def test_a_stored_image_that_cannot_be_decoded_is_refused(self):
        self.file = self._image("broken.png", b"\x89PNG\r\n\x1a\nfakedata")
        resp = self._edit(prompt="make it blue")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.json(), {"detail": "This image cannot be read."})

    def test_a_vanished_blob_is_a_404(self):
        self.file.content.storage.delete(self.file.content.name)
        resp = self._edit(prompt="make it blue")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_edit_missing_prompt(self):
        resp = self._edit(prompt="")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("prompt", resp.json())

    def test_edit_refuses_an_unknown_size(self):
        resp = self._edit(prompt="make it red", size="12x12")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("size", resp.json())

    def test_the_service_failing_is_not_the_prompts_fault(self):
        for error in (
            ImageGenerationError("API down"),
            ImageGenerationError("API down", rejected=True, status=401),
        ):
            with self.subTest(status=error.status):
                self.edit.side_effect = error
                task = self._done(self._edit(prompt="make it red"))
                self.assertEqual(task["status"], "failed")
                self.assertEqual(task["error"], "Image editing failed.")
                self.assertIsNone(task["content_url"])

    def test_a_prompt_the_model_refuses_is_said_so(self):
        self.edit.side_effect = ImageGenerationError(
            "content policy", rejected=True, status=400
        )
        task = self._done(self._edit(prompt="something it will not draw"))
        self.assertEqual(task["error"], "The image model refused this request.")

    def test_access_is_asked_again_when_the_task_runs(self):
        with patch("workspace.ai.tasks.images.image_edit.delay") as delay:
            accepted = self._edit(prompt="x")
        File.objects.filter(pk=self.file.pk).update(
            owner=User.objects.create_user(username="heir", password="pw")
        )
        image_edit(delay.call_args[0][0])
        task = self._done(accepted)
        self.assertEqual(task["error"], "This file can no longer be edited.")
        self.edit.assert_not_called()

    def test_the_picture_follows_the_access_to_the_file(self):
        task = self._done(self._edit(prompt="x"))
        File.objects.filter(pk=self.file.pk).update(
            owner=User.objects.create_user(username="heir", password="pw")
        )
        response = self.client.get(task["content_url"])
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_picture_of_a_file_since_quarantined_is_refused(self):
        task = self._done(self._edit(prompt="x"))
        with patch(
            "workspace.files.views.context.blocked_reason",
            return_value="infected: Unit.Test",
        ):
            response = self.client.get(task["content_url"])
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_someone_elses_picture_answers_like_an_unknown_one(self):
        task = self._done(self._edit(prompt="x"))
        self.client.force_authenticate(
            User.objects.create_user(username="other", password="pw")
        )
        hidden = self.client.get(task["content_url"])
        unknown = self.client.get(f"/api/v1/ai/tasks/{uuid.uuid4()}/content")
        self.assertEqual((hidden.status_code, hidden.content), (404, unknown.content))

    def test_the_picture_is_purged_with_its_task_after_a_day(self):
        task = self._done(self._edit(prompt="x"))
        name = image_edit_blobs.result_name(task["uuid"])
        purge_ai_tasks()
        self.assertTrue(default_storage.exists(name))
        AITask.objects.filter(pk=task["uuid"]).update(
            completed_at=timezone.now() - timedelta(days=2)
        )
        with self.captureOnCommitCallbacks(execute=True):
            purge_ai_tasks()
        self.assertFalse(AITask.objects.filter(pk=task["uuid"]).exists())
        self.assertFalse(default_storage.exists(name))


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditPromptEndpointTests(AIEditCase):
    def setUp(self):
        super().setUp()
        patcher = patch(
            "workspace.ai.services.edit_prompts.refine_edit_prompt",
            return_value="Remove the man in red.",
        )
        self.refine = patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_prompt_comes_back_reworded(self):
        task = self._done(self._post("ai-edit-prompt", prompt="remove the guy"))
        self.assertEqual(task["result"], "Remove the man in red.")
        picture, prompt = self.refine.call_args[0]
        self.assertEqual((opened(picture).size, prompt), ((80, 60), "remove the guy"))

    def test_the_vision_model_sees_the_version_being_refined(self):
        self._post(
            "ai-edit-prompt",
            prompt="and the dog",
            file=SimpleUploadedFile("edit.png", picture_bytes(size=(50, 50))),
        )
        self.assertEqual(opened(self.refine.call_args[0][0]).size, (50, 50))

    def test_the_picture_of_a_task_that_never_ran_goes_with_its_row(self):
        with patch("workspace.ai.tasks.images.image_edit.delay"):
            task = self._done(self._post("ai-edit-prompt", prompt="remove the guy"))
        name = image_edit_blobs.source_name(task["uuid"])
        self.assertTrue(default_storage.exists(name))
        with self.captureOnCommitCallbacks(execute=True):
            AITask.objects.get(pk=task["uuid"]).delete()
        self.assertFalse(default_storage.exists(name))

    def test_a_source_that_cannot_be_read_does_not_tell_where_it_was(self):
        with patch(
            "workspace.ai.services.image_edit_blobs.read",
            side_effect=OSError("/srv/media/secret"),
        ):
            task = self._done(self._post("ai-edit-prompt", prompt="remove the guy"))
        self.assertEqual(task["error"], "Image editing failed.")

    def test_a_source_that_cannot_be_stored_does_not_tell_where_it_was(self):
        self.client.raise_request_exception = False
        with patch(
            "workspace.ai.services.image_edit_blobs.store",
            side_effect=PermissionError("/srv/media/secret"),
        ):
            self._post("ai-edit-prompt", prompt="remove the guy")
        task = AITask.objects.get()
        self.assertEqual(task.status, AITask.Status.FAILED)
        self.assertEqual(task.error, "The task could not be prepared.")

    def test_a_source_that_cannot_be_removed_keeps_the_result(self):
        with patch.object(default_storage, "delete", side_effect=OSError("boom")):
            task = self._done(self._post("ai-edit-prompt", prompt="remove the guy"))
        self.assertEqual(task["status"], "completed")

    def test_a_picture_that_cannot_be_removed_does_not_keep_the_other(self):
        task_uuid = uuid.uuid4()
        source = image_edit_blobs.source_name(task_uuid)
        result = image_edit_blobs.result_name(task_uuid)
        for name in (source, result):
            image_edit_blobs.store(name, b"picture")
        real = default_storage.delete

        def stuck_source(name):
            if name == source:
                raise PermissionError(name)
            real(name)

        with (
            patch.object(default_storage, "delete", side_effect=stuck_source),
            patch.object(default_storage, "delete_prefix", side_effect=OSError),
        ):
            image_edit_blobs.delete_task_pictures(task_uuid)
        self.assertFalse(default_storage.exists(result))

    def test_a_storage_that_cannot_be_listed_does_not_stop_the_purge(self):
        with patch.object(default_storage, "scan", side_effect=OSError("boom")):
            self.assertEqual(purge_ai_tasks()["deleted"], 0)

    def test_a_vision_model_that_fails_fails_the_task(self):
        self.refine.side_effect = PromptRefinementError("down")
        task = self._done(self._post("ai-edit-prompt", prompt="remove the guy"))
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error"], "The prompt could not be reworded.")


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditSweepTests(IsolatedMediaRootMixin, AIEditCase):
    """The sweep walks the whole folder: it gets one of its own."""

    def setUp(self):
        super().setUp()
        patcher = patch(
            "workspace.ai.services.edit_prompts.refine_edit_prompt",
            return_value="Remove the man in red.",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_purge_removes_the_pictures_no_task_holds(self):
        kept = self._done(self._post("ai-edit-prompt", prompt="x"))
        held = image_edit_blobs.result_name(kept["uuid"])
        image_edit_blobs.store(held, b"picture")
        orphan = image_edit_blobs.source_name(uuid.uuid4())
        image_edit_blobs.store(orphan, b"picture")
        purge_ai_tasks()
        self.assertFalse(default_storage.exists(orphan))
        self.assertTrue(default_storage.exists(held))


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditAbandonedTests(IsolatedMediaRootMixin, AIEditCase):
    def test_the_purge_drops_an_edit_that_never_reached_a_worker(self):
        with patch("workspace.ai.tasks.images.image_edit.apply_async"):
            task_uuid = self._post("ai-edit", prompt="x").json()["uuid"]
        source = image_edit_blobs.source_name(task_uuid)
        self.assertTrue(default_storage.exists(source))

        purge_ai_tasks()
        self.assertTrue(AITask.objects.filter(pk=task_uuid).exists())

        AITask.objects.filter(pk=task_uuid).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        claims = []

        # A worker that turns up once the purge has picked its rows.
        def claim_late(instance, **kwargs):
            claims.append(claim_task(instance))

        pre_delete.connect(claim_late, sender=AITask)
        self.addCleanup(pre_delete.disconnect, claim_late, sender=AITask)
        with self.captureOnCommitCallbacks(execute=True):
            purge_ai_tasks()
        self.assertEqual(claims, [False])
        self.assertFalse(AITask.objects.filter(pk=task_uuid).exists())
        self.assertFalse(default_storage.exists(source))


@override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
class AIEditGateTests(AIEditCase):
    """Who may use it, the same on both endpoints: each spends the AI budget."""

    PATHS = ("ai-edit", "ai-edit-prompt")

    def setUp(self):
        super().setUp()
        self.calls = MagicMock()
        for target in (
            "workspace.ai.services.image.ai_edit_image",
            "workspace.ai.services.edit_prompts.refine_edit_prompt",
        ):
            patcher = patch(target, self.calls)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _assert_refused(self, expected):
        for path in self.PATHS:
            with self.subTest(path=path):
                resp = self._post(path, prompt="make it red")
                self.assertEqual(resp.status_code, expected)
                self.assertIn("detail", resp.json())
        self.calls.assert_not_called()

    def test_not_owner(self):
        other = User.objects.create_user(username="other", password="pw")
        self.client.force_authenticate(other)
        self._assert_refused(status.HTTP_404_NOT_FOUND)

    def test_someone_the_image_is_shared_with_cannot_spend_the_budget(self):
        other = User.objects.create_user(username="other", password="pw")
        FileShare.objects.create(
            file=self.file,
            shared_by=self.user,
            shared_with=other,
            permission=FileShare.Permission.READ_WRITE,
        )
        self.client.force_authenticate(other)
        self._assert_refused(status.HTTP_403_FORBIDDEN)

    def test_only_an_image_is_edited(self):
        File.objects.filter(pk=self.file.pk).update(type="pdf", category="document")
        self._assert_refused(status.HTTP_400_BAD_REQUEST)

    def test_no_image_model(self):
        with override_settings(AI_IMAGE_MODEL=""):
            self._assert_refused(status.HTTP_503_SERVICE_UNAVAILABLE)

    def test_an_image_model_without_a_provider_key(self):
        with override_settings(AI_API_KEY=""):
            self._assert_refused(status.HTTP_503_SERVICE_UNAVAILABLE)


class AIEditViewerTests(AIEditCase):
    """What the image viewer offers."""

    def _context(self, permission=FilePermission.MANAGE):
        viewer = ImageViewer(self.file)
        viewer._permission = permission
        request = RequestFactory().get("/")
        request.user = self.user
        return viewer.get_context(request)

    @override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
    def test_offered_to_who_may_edit_the_file(self):
        self.assertTrue(self._context()["ai_edit_available"])
        self.assertFalse(self._context(FilePermission.WRITE)["ai_edit_available"])
        self.assertFalse(self._context(None)["ai_edit_available"])

    def test_not_offered_without_a_provider_key(self):
        # docker-compose.yml names an image model whether or not there is a key.
        with override_settings(AI_IMAGE_MODEL="dall-e-3", AI_API_KEY=""):
            self.assertFalse(self._context()["ai_edit_available"])

    @override_settings(AI_IMAGE_MODEL="test-model", AI_API_KEY="test-key")
    def test_rewording_is_on_until_switched_off(self):
        self.assertTrue(self._context()["ai_edit_refine"])
        set_setting(self.user, "files", "ai_edit_refine", False)
        self.assertFalse(self._context()["ai_edit_refine"])
