import io
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from PIL import ExifTags, Image

from workspace.common.vectors import nearest
from workspace.common.vectors.encoding import from_bytes
from workspace.files.models import File
from workspace.files.services import tree
from workspace.photos.indexes import FACE_EMBEDDINGS
from workspace.photos.models import Face, FaceAnalysis, FaceCluster
from workspace.photos.services.detection.base import DetectedFace
from workspace.photos.services.detection.scrfd_arcface import ScrfdArcFaceBackend
from workspace.photos.services.detection.yunet_sface import YuNetSFaceBackend
from workspace.photos.services.face_analysis import (
    FACE_ANALYSIS_VERSION,
    analyze_faces,
    forget_faces,
    is_face_candidate,
    pending_faces_qs,
)

from .faces import FacesTestMixin, faces_on, opt_in
from .images import ALICE, BOB, faces_png, upload

User = get_user_model()


@faces_on
class AnalyzeFacesTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)

    def test_stores_each_face_with_its_box_crop_and_vector(self):
        photo = upload(
            self.user,
            "pair.png",
            faces_png((ALICE, (40, 50, 100)), (BOB, (240, 100, 80))),
        )

        faces = analyze_faces(photo)

        self.assertEqual(len(faces), 2)
        alice = min(faces, key=lambda face: face.box_x)
        self.assertAlmostEqual(alice.box_x, 40 / 400)
        self.assertAlmostEqual(alice.box_y, 50 / 300)
        self.assertAlmostEqual(alice.box_width, 100 / 400)
        self.assertAlmostEqual(alice.box_height, 100 / 300)
        self.assertEqual(len(alice.landmarks), 5)
        self.assertEqual(alice.owner_id, self.user.pk)
        for face in faces:
            face.refresh_from_db()
            self.assertTrue(default_storage.exists(face.crop))
            self.assertIsNotNone(from_bytes(face.embedding, FACE_EMBEDDINGS.dims))
        hits = nearest(
            FACE_EMBEDDINGS,
            from_bytes(alice.embedding, FACE_EMBEDDINGS.dims),
            partition=self.user.pk,
            k=2,
        )
        self.assertEqual(hits[0][0], alice.pk)
        analysis = FaceAnalysis.objects.get(file=photo)
        self.assertEqual(analysis.face_count, 2)
        self.assertEqual(analysis.backend, "fake")
        self.assertEqual(analysis.content_hash, photo.content_hash)

    @override_settings(PHOTOS_FACES_DECODE_SIZE=100)
    def test_the_models_read_the_photo_as_displayed_and_scaled_down(self):
        # Stored on its side: its red left half is the top of what is displayed.
        stored = Image.new("RGB", (400, 200), (20, 20, 220))
        stored.paste((220, 20, 20), (0, 0, 200, 200))
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        buffer = io.BytesIO()
        stored.save(buffer, format="PNG", exif=exif)
        photo = upload(self.user, "sideways.png", buffer.getvalue())

        with patch(
            "workspace.photos.services.face_analysis.detect_faces", return_value=[]
        ) as detect:
            analyze_faces(photo)

        pixels = detect.call_args.args[0]
        self.assertEqual((pixels.shape, pixels.dtype), ((100, 50, 3), np.uint8))
        self.assertEqual(pixels[10, 25].tolist(), [220, 20, 20])
        self.assertEqual(pixels[90, 25].tolist(), [20, 20, 220])

    def test_a_photo_without_faces_is_recorded_as_analyzed(self):
        photo = upload(self.user, "landscape.png", faces_png())

        self.assertEqual(analyze_faces(photo), [])

        self.assertEqual(FaceAnalysis.objects.get(file=photo).face_count, 0)
        self.assertNotIn(photo, pending_faces_qs())

    def test_an_undecodable_photo_is_recorded_as_analyzed(self):
        photo = upload(self.user, "broken.png", faces_png())
        File.objects.filter(pk=photo.pk).update(type="png")
        photo.content.save("broken.png", ContentFile(b"not a picture"), save=False)

        self.assertEqual(analyze_faces(photo), [])
        self.assertTrue(FaceAnalysis.objects.filter(file=photo).exists())

    @override_settings(PHOTOS_FACES_MIN_SIZE=50)
    def test_drops_faces_too_small_to_tell_apart(self):
        photo = upload(
            self.user,
            "crowd.png",
            faces_png((ALICE, (40, 50, 100)), (BOB, (240, 100, 30))),
        )

        faces = analyze_faces(photo)

        self.assertEqual(len(faces), 1)

    @override_settings(PHOTOS_FACES_MAX_PER_PHOTO=1)
    def test_keeps_the_configured_number_of_faces_at_most(self):
        photo = upload(
            self.user,
            "pair.png",
            faces_png((ALICE, (40, 50, 100)), (BOB, (240, 100, 80))),
        )

        self.assertEqual(len(analyze_faces(photo)), 1)

    def test_reanalysis_keeps_what_the_user_decided(self):
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        (face,) = analyze_faces(photo)
        cluster = FaceCluster.objects.create(owner=self.user)
        Face.objects.filter(pk=face.pk).update(
            cluster=cluster, assignment=Face.Assignment.CONFIRMED
        )
        FaceCluster.objects.filter(pk=cluster.pk).update(cover=face)
        old_crop = Face.objects.get(pk=face.pk).crop

        with self.captureOnCommitCallbacks(execute=True):
            (new_face,) = analyze_faces(photo)

        new_face.refresh_from_db()
        self.assertNotEqual(new_face.pk, face.pk)
        self.assertEqual(new_face.cluster_id, cluster.pk)
        self.assertEqual(new_face.assignment, Face.Assignment.CONFIRMED)
        cluster.refresh_from_db()
        self.assertEqual(cluster.cover_id, new_face.pk)
        self.assertFalse(default_storage.exists(old_crop))
        self.assertFalse(Face.objects.filter(pk=face.pk).exists())

    def _replace_with_nobody(self, photo):
        photo.content.save("empty.png", ContentFile(faces_png()), save=False)
        self.assertEqual(analyze_faces(photo), [])

    def test_a_face_gone_from_an_edited_photo_leaves_its_cluster_up_to_date(self):
        cropped, kept = (
            upload(self.user, name, faces_png((ALICE, (40, 50, 100))))
            for name in ("alice-1.png", "alice-2.png")
        )
        cluster = FaceCluster.objects.create(owner=self.user)
        (gone,), (left,) = analyze_faces(cropped), analyze_faces(kept)
        Face.objects.filter(pk__in=[gone.pk, left.pk]).update(cluster=cluster)
        FaceCluster.objects.filter(pk=cluster.pk).update(cover=gone, face_count=2)

        self._replace_with_nobody(cropped)

        cluster.refresh_from_db()
        self.assertEqual(cluster.cover_id, left.pk)
        self.assertEqual(cluster.face_count, 1)
        self.assertIsNotNone(cluster.centroid)

    def test_a_cluster_an_edited_photo_emptied_goes(self):
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        (face,) = analyze_faces(photo)
        cluster = FaceCluster.objects.create(owner=self.user)
        Face.objects.filter(pk=face.pk).update(cluster=cluster)

        self._replace_with_nobody(photo)

        self.assertFalse(FaceCluster.objects.filter(pk=cluster.pk).exists())


@faces_on
class CandidateTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def test_not_a_candidate_until_the_user_opts_in(self):
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))

        self.assertFalse(is_face_candidate(photo))
        self.assertIsNone(analyze_faces(photo))
        self.assertNotIn(photo, pending_faces_qs())

        opt_in(self.user)
        self.assertTrue(is_face_candidate(photo))
        self.assertIn(photo, pending_faces_qs())

    @override_settings(PHOTOS_FACES_ENABLED=False)
    def test_not_a_candidate_on_an_instance_without_the_feature(self):
        opt_in(self.user)
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))

        self.assertIsNone(analyze_faces(photo))
        self.assertFalse(Face.objects.exists())

    def test_group_photos_are_not_read(self):
        opt_in(self.user)
        group = Group.objects.create(name="Team")
        self.user.groups.add(group)
        folder = tree.create_folder(owner=self.user, name="Team", group=group)
        photo = upload(
            self.user, "team.png", faces_png((ALICE, (40, 50, 100))), parent=folder
        )

        self.assertFalse(is_face_candidate(photo))
        self.assertNotIn(photo, pending_faces_qs())

    def test_new_bytes_make_a_photo_pending_again(self):
        opt_in(self.user)
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        analyze_faces(photo)
        self.assertNotIn(photo, pending_faces_qs())

        File.objects.filter(pk=photo.pk).update(content_hash="0" * 64)

        self.assertIn(photo, pending_faces_qs())

    def test_another_backend_makes_a_photo_pending_again(self):
        opt_in(self.user)
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        analyze_faces(photo)

        FaceAnalysis.objects.filter(file=photo).update(backend="yunet_sface")

        self.assertIn(photo, pending_faces_qs())

    def test_an_older_pipeline_makes_a_photo_pending_again(self):
        opt_in(self.user)
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        analyze_faces(photo)
        self.assertNotIn(photo, pending_faces_qs())

        FaceAnalysis.objects.filter(file=photo).update(
            version=FACE_ANALYSIS_VERSION - 1
        )

        self.assertIn(photo, pending_faces_qs())

    def test_forgetting_a_photo_drops_its_faces_and_crops(self):
        opt_in(self.user)
        photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))
        (face,) = analyze_faces(photo)
        crop = Face.objects.get(pk=face.pk).crop

        with self.captureOnCommitCallbacks(execute=True):
            forget_faces(photo)

        self.assertFalse(Face.objects.filter(file=photo).exists())
        self.assertFalse(FaceAnalysis.objects.filter(file=photo).exists())
        self.assertFalse(default_storage.exists(crop))
        self.assertEqual(
            nearest(
                FACE_EMBEDDINGS,
                [1.0] * FACE_EMBEDDINGS.dims,
                partition=self.user.pk,
                k=5,
            ),
            [],
        )


@faces_on
class AnalysisFailureTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        opt_in(self.user)
        self.photo = upload(self.user, "alice.png", faces_png((ALICE, (40, 50, 100))))

    def test_turning_faces_off_during_the_analysis_stores_nothing(self):
        from workspace.photos.services.detection.fake import FakeFaceBackend
        from workspace.photos.services.face_preferences import FACES_ENABLED, MODULE
        from workspace.users.services.settings import set_setting

        real_detect = FakeFaceBackend.detect
        written = []
        real_save = default_storage.save

        def detect_then_opt_out(backend, image):
            # The user turns it off while the models run: the purge that
            # follows must not be undone by this analysis committing after it.
            with patch("workspace.photos.tasks.purge_faces.delay"):
                set_setting(self.user, MODULE, FACES_ENABLED, False)
            return real_detect(backend, image)

        def save(name, content):
            written.append(real_save(name, content))
            return written[-1]

        with (
            patch.object(FakeFaceBackend, "detect", detect_then_opt_out),
            patch.object(default_storage, "save", side_effect=save),
        ):
            self.assertIsNone(analyze_faces(self.photo))

        self.assertFalse(Face.objects.exists())
        self.assertFalse(FaceAnalysis.objects.exists())
        self.assertTrue(written)
        self.assertFalse(any(default_storage.exists(name) for name in written))

    def test_a_failing_backend_stores_nothing_and_leaves_the_photo_pending(self):
        with (
            patch(
                "workspace.photos.services.detection.fake.FakeFaceBackend.detect",
                side_effect=RuntimeError("model crashed"),
            ),
            self.assertLogs("workspace.photos.services.face_analysis", "ERROR"),
        ):
            self.assertIsNone(analyze_faces(self.photo))

        self.assertFalse(FaceAnalysis.objects.exists())
        self.assertIn(self.photo, pending_faces_qs())

    @override_settings(PHOTOS_FACE_BACKEND="yunet-sface")
    def test_a_misconfigured_backend_leaves_the_photo_pending(self):
        with self.assertLogs("workspace.photos.services.face_analysis", "ERROR"):
            self.assertIsNone(analyze_faces(self.photo))

        self.assertFalse(FaceAnalysis.objects.exists())

    def test_a_photo_replaced_while_it_was_read_keeps_nothing(self):
        written = []
        real_save = default_storage.save

        def save_then_replace(name, content):
            written.append(real_save(name, content))
            File.objects.filter(pk=self.photo.pk).update(content_hash="f" * 64)
            return written[-1]

        with patch.object(default_storage, "save", side_effect=save_then_replace):
            self.assertIsNone(analyze_faces(self.photo))

        self.assertFalse(Face.objects.exists())
        self.assertFalse(FaceAnalysis.objects.exists())
        self.assertTrue(written)
        self.assertFalse(any(default_storage.exists(name) for name in written))

    @override_settings(PHOTOS_FACES_MAX_FILE_BYTES=10)
    def test_an_oversized_original_is_recorded_without_reading_it(self):
        with patch(
            "workspace.photos.services.detection.fake.FakeFaceBackend.detect"
        ) as detect:
            self.assertEqual(analyze_faces(self.photo), [])

        detect.assert_not_called()
        self.assertEqual(FaceAnalysis.objects.get(file=self.photo).face_count, 0)

    def test_a_blob_that_cannot_be_opened_is_tried_again_later(self):
        with (
            patch.object(type(self.photo.content), "open", side_effect=OSError("gone")),
            self.assertLogs("workspace.photos.services.photo_decoding", "WARNING"),
        ):
            self.assertIsNone(analyze_faces(self.photo))

        self.assertIn(self.photo, pending_faces_qs())


class QualityTests(TestCase):
    def test_a_calibrated_backend_scores_the_length_of_the_embedding(self):
        backend = YuNetSFaceBackend()
        backend.norm_quality = (2.0, 12.0)
        # A detector this unsure does not lower it: the length says it all.
        face = DetectedFace(box=(0, 0, 8, 8), landmarks=np.zeros((5, 2)), score=0.1)
        aligned = np.zeros((112, 112, 3), np.uint8)

        def quality(*vector):
            return backend.quality(face, aligned, np.array(vector))

        self.assertAlmostEqual(quality(3.0, 4.0), 0.3)  # length 5
        self.assertEqual(quality(1.0, 0.0), 0.0)
        self.assertEqual(quality(20.0, 0.0), 1.0)

    def test_otherwise_a_small_or_blurred_face_scores_lower(self):
        backend = ScrfdArcFaceBackend()
        rng = np.random.default_rng(0)
        sharp = rng.integers(0, 255, (112, 112, 3), dtype=np.uint8)
        flat = np.full((112, 112, 3), 128, dtype=np.uint8)
        large = DetectedFace(
            box=(0, 0, 112, 112), landmarks=np.zeros((5, 2)), score=1.0
        )
        small = DetectedFace(box=(0, 0, 56, 56), landmarks=np.zeros((5, 2)), score=1.0)
        embedding = np.ones(512)

        self.assertEqual(backend.sharpness(sharp), 1.0)
        self.assertEqual(backend.sharpness(flat), 0.0)
        self.assertEqual(backend.quality(large, sharp, embedding), 1.0)
        self.assertEqual(backend.quality(small, sharp, embedding), 0.75)
        self.assertEqual(backend.quality(large, flat, embedding), 0.5)
