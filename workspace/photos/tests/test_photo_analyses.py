"""The models that read a photo whose content just landed: one task for those
that share its decoding, one each otherwise."""

from contextlib import ExitStack
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.files.services.processors import get_processor, run_pipeline
from workspace.files.tests.rasters import dng_bytes, heic_bytes
from workspace.files.tests.videos import clip_bytes
from workspace.photos import tasks
from workspace.photos.models import Face, MediaItem, PhotoEmbedding
from workspace.photos.services import photo_decoding
from workspace.photos.services.face_analysis import analyze_faces, pending_faces_qs
from workspace.photos.services.photo_embeddings import embed_file, pending_embeddings_qs
from workspace.photos.services.sensitive_photos import (
    check_photo,
    pending_sensitive_qs,
)

from .embeddings import embeddings_on, ffmpeg_installed
from .faces import FacesTestMixin, faces_on, opt_in
from .images import (
    ALICE,
    BOB,
    faces_png,
    jpeg_bytes,
    make_photo,
    png_bytes,
    upload,
)

User = get_user_model()

# People found by their body are left out: the faces queue that analysis on a
# task of its own, and its detector has no fake, only weights to download.
sensitive_detection_on = override_settings(
    PHOTOS_SENSITIVE_DETECTION_ENABLED=True,
    PHOTOS_SENSITIVE_BACKEND="fake",
    PHOTOS_APPEARANCES_ENABLED=False,
)

ALL = ["faces", "embeddings", "sensitive"]
TASKS = (
    "analyze_photo",
    "analyze_photo_faces",
    "analyze_video_faces",
    "embed_photo",
    "embed_video",
    "check_sensitive_photo",
    "check_sensitive_video",
)


@faces_on
@embeddings_on
@sensitive_detection_on
class PhotoAnalysesTestCase(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)


class QueueTests(PhotoAnalysesTestCase):
    def _queued(self, run):
        """The tasks *run* sends once it commits, with their arguments."""
        sent = {}

        def record(name):
            return lambda *args: sent.setdefault(name, args)

        with ExitStack() as patches, self.captureOnCommitCallbacks(execute=True):
            for name in TASKS:
                patches.enter_context(
                    patch.object(getattr(tasks, name), "delay", record(name))
                )
            run()
        return sent

    def _enqueue(self, file_obj, names=ALL):
        return self._queued(lambda: get_processor("faces").enqueue(file_obj, names))

    def test_a_heic_photo_gets_one_task(self):
        photo = upload(self.user, "a.heic", heic_bytes())

        self.assertEqual(
            self._queued(lambda: run_pipeline(photo.uuid)),
            {"analyze_photo": (str(photo.pk), ALL)},
        )

    def test_any_other_photo_gets_one_task_per_model(self):
        for name, data in (
            ("a.jpg", jpeg_bytes()),
            ("a.dng", dng_bytes()),
            ("a.png", png_bytes()),
        ):
            with self.subTest(name=name):
                photo = upload(self.user, name, data)

                self.assertEqual(
                    self._enqueue(photo),
                    dict.fromkeys(
                        ("analyze_photo_faces", "embed_photo", "check_sensitive_photo"),
                        (str(photo.pk),),
                    ),
                )

    def test_a_model_alone_keeps_its_own_task(self):
        photo = upload(self.user, "a.heic", heic_bytes())

        self.assertEqual(
            self._enqueue(photo, ["embeddings"]), {"embed_photo": (str(photo.pk),)}
        )

    @override_settings(PHOTOS_EMBEDDING_BACKEND="remote")
    def test_a_remote_model_never_holds_up_the_others(self):
        photo = upload(self.user, "a.heic", heic_bytes())

        self.assertEqual(
            self._enqueue(photo),
            {
                "analyze_photo": (str(photo.pk), ["faces", "sensitive"]),
                "embed_photo": (str(photo.pk),),
            },
        )

    @ffmpeg_installed()
    def test_a_video_gets_one_task_per_model(self):
        video = upload(self.user, "clip.webm", clip_bytes("clip.webm"))

        self.assertEqual(
            self._enqueue(video),
            dict.fromkeys(
                ("analyze_video_faces", "embed_video", "check_sensitive_video"),
                (str(video.pk),),
            ),
        )


class AnalyzePhotoTests(PhotoAnalysesTestCase):
    def _photo(self, name="a.png"):
        return make_photo(
            self.user,
            name,
            timezone.now(),
            data=faces_png((ALICE, (40, 50, 100)), (BOB, (200, 60, 120))),
        )

    def _found(self, photo):
        """What the three models stored about *photo*."""
        (vector,) = PhotoEmbedding.objects.filter(file=photo)
        return (
            [
                (face.box_x, face.box_y, bytes(face.embedding))
                for face in Face.objects.filter(file=photo).order_by("box_x")
            ],
            bytes(vector.embedding),
            MediaItem.objects.get(file=photo).sensitive_score,
        )

    def test_one_decoding_gives_what_three_would(self):
        together, alone = self._photo("a.png"), self._photo("b.png")
        for analyze in (analyze_faces, embed_file, check_photo):
            analyze(alone)

        with patch.object(
            photo_decoding, "_upright", wraps=photo_decoding._upright
        ) as decode:
            tasks.analyze_photo.run(str(together.pk), ALL)

        self.assertEqual(decode.call_count, 1)
        self.assertEqual(self._found(together), self._found(alone))
        self.assertEqual(len(self._found(together)[0]), 2)

    def test_an_analysis_that_fails_leaves_the_photo_pending_for_it_alone(self):
        photo = self._photo()

        with (
            patch(
                "workspace.photos.services.face_analysis.analyze_faces",
                side_effect=OperationalError("database is locked"),
            ),
            self.assertLogs(tasks.logger, "ERROR") as logs,
        ):
            tasks.analyze_photo.run(str(photo.pk), ALL)

        self.assertIn(f"Analysis faces failed on {photo.pk}", logs.output[0])
        self.assertIn(photo, pending_faces_qs())
        self.assertNotIn(photo, pending_embeddings_qs())
        self.assertNotIn(photo, pending_sensitive_qs())

    def test_only_the_models_asked_for_run_the_sensitive_check_first(self):
        ran = []
        recorded = {
            name: lambda _uuid, name=name: ran.append(name)
            for name in tasks._PHOTO_ANALYSES
        }

        for names in (ALL, ["faces", "sensitive"], ["faces", "embeddings"]):
            ran.append(names)
            with patch.dict(tasks._PHOTO_ANALYSES, recorded):
                tasks.analyze_photo.run("any", names)

        self.assertEqual(
            ran,
            [ALL, "sensitive", "faces", "embeddings"]
            + [["faces", "sensitive"], "sensitive", "faces"]
            + [["faces", "embeddings"], "faces", "embeddings"],
        )

    def test_an_upload_ends_with_every_analysis_done(self):
        with self.captureOnCommitCallbacks(execute=True):
            photo = upload(self.user, "a.heic", heic_bytes())

        for pending in (pending_faces_qs, pending_embeddings_qs, pending_sensitive_qs):
            self.assertNotIn(photo, pending())
        self.assertTrue(MediaItem.objects.get(file=photo).sensitive_model)
        self.assertTrue(PhotoEmbedding.objects.filter(file=photo).exists())
        self.assertEqual(photo.face_analysis.content_hash, photo.content_hash)
