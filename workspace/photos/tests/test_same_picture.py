"""A photo converted without loss keeps what the library read from it."""

from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from workspace.core.events import subscriber_name
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.models import File
from workspace.files.services.optimization import optimize_item
from workspace.files.services.processors import run_pipeline_on_event
from workspace.photos.models import (
    AppearanceAnalysis,
    FaceAnalysis,
    MediaItem,
    PhotoEmbedding,
)
from workspace.photos.services.details import current_photo_item
from workspace.photos.services.same_picture import carry_over_faces

from .images import jpeg_bytes, make_photo

User = get_user_model()

TAGGED_AT = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)


class ConvertedPhotoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.photo = make_photo(
            self.user,
            "beach.jpg",
            datetime(2026, 7, 14, 10, 0, tzinfo=UTC),
            data=jpeg_bytes(size=(640, 480), make="Canon", model="EOS R6"),
            camera_make="Canon",
            camera_model="EOS R6",
            sensitive_model="nsfw",
            sensitive_score=0.01,
        )
        self.read_hash = self.photo.content_hash
        MediaItem.objects.filter(file=self.photo).update(sensitive_hash=self.read_hash)
        now = timezone.now()
        FaceAnalysis.objects.create(
            file=self.photo,
            owner=self.user,
            content_hash=self.read_hash,
            backend="insightface",
            version=1,
            face_count=0,
            analyzed_at=now,
        )
        AppearanceAnalysis.objects.create(
            file=self.photo,
            owner=self.user,
            content_hash=self.read_hash,
            model="clip",
            version=1,
            analyzed_at=now,
        )
        # Tagged once: a tag the user took off since is not placed again.
        PhotoEmbedding.objects.create(
            file=self.photo,
            owner=self.user,
            content_hash=self.read_hash,
            model="clip",
            analyzed_at=now,
            auto_tagged_at=TAGGED_AT,
        )

    def _optimize(self):
        with (
            held_subscribers() as held,
            self.captureOnCommitCallbacks(execute=True),
        ):
            optimize_item(self.user, self.photo)
        self.photo.refresh_from_db()
        self.assertNotEqual(self.photo.content_hash, self.read_hash)
        return held

    def _run_pipeline(self, held):
        name = subscriber_name(run_pipeline_on_event)
        [pipeline] = [
            h
            for h in held
            if h.name == name and h.event["type"] == "files.file.updated"
        ]
        with patch("workspace.photos.services.analysis.analyze_media") as analyze:
            pipeline.run()
        # Outside the pipeline, which logs and swallows what a step raises.
        analyze.assert_not_called()

    def test_the_update_says_the_picture_is_the_same(self):
        held = self._optimize()

        told = {
            h.event["data"]["converted_from"]
            for h in held
            if h.event["type"] == "files.file.updated"
        }
        self.assertEqual(told, {self.read_hash})

    def test_every_analysis_is_kept_for_the_new_bytes(self):
        self._run_pipeline(self._optimize())

        new_hash = self.photo.content_hash
        item = MediaItem.objects.get(file=self.photo)
        self.assertEqual(item.content_hash, new_hash)
        self.assertEqual(item.sensitive_hash, new_hash)
        self.assertEqual(
            FaceAnalysis.objects.get(file=self.photo).content_hash, new_hash
        )
        self.assertEqual(
            AppearanceAnalysis.objects.get(file=self.photo).content_hash, new_hash
        )
        embedding = PhotoEmbedding.objects.get(file=self.photo)
        self.assertEqual(embedding.content_hash, new_hash)
        self.assertEqual(embedding.auto_tagged_at, TAGGED_AT)

    def test_its_camera_still_shows(self):
        self._run_pipeline(self._optimize())

        item = current_photo_item(File.objects.get(pk=self.photo.pk))
        self.assertIsNotNone(item)
        self.assertEqual(item.camera_model, "EOS R6")

    def test_an_analysis_of_other_bytes_is_left_to_be_read_again(self):
        FaceAnalysis.objects.filter(file=self.photo).update(content_hash="older")

        self.assertFalse(carry_over_faces(self.photo, self.read_hash))
        self.assertEqual(
            FaceAnalysis.objects.get(file=self.photo).content_hash, "older"
        )
