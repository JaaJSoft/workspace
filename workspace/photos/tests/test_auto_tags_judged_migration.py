"""The data migration that records which tags the photos tagged before it
were judged for, so the catch-up judges them for the tags their model's
table gained since and never again for a tag their owner took off."""

import importlib
from datetime import UTC, datetime

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from workspace.common.tests.migrations import schema_editor_stub
from workspace.photos.models import PhotoEmbedding

from .images import jpeg_bytes, upload

# Migration module names are not valid identifiers, so import by string.
migration = importlib.import_module(
    "workspace.photos.migrations.0029_photo_embedding_auto_tags_judged"
)

User = get_user_model()

_TAGGED = datetime(2026, 11, 1, tzinfo=UTC)


class AutoTagsJudgedMigrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def _row(self, model, *, timestamp=None, tagged=True):
        photo = upload(self.user, "photo.jpg", jpeg_bytes())
        return PhotoEmbedding.objects.create(
            file=photo,
            owner=self.user,
            model=model,
            timestamp=timestamp,
            analyzed_at=_TAGGED,
            auto_tagged_at=_TAGGED if tagged else None,
        )

    def _judged(self, row):
        self._migrate()
        row.refresh_from_db()
        return row.auto_tags_judged

    def _migrate(self):
        migration.record_judged_tags(apps, schema_editor_stub())

    def test_a_tagged_photo_was_judged_for_its_models_photo_table(self):
        row = self._row("siglip2_base")

        judged = self._judged(row)

        self.assertIn("Dog", judged)
        self.assertIn("Swimming pool", judged)
        self.assertNotIn("Food", judged)

    def test_a_tagged_video_was_judged_for_its_models_video_table(self):
        row = self._row("siglip2_base", timestamp=4.0)

        judged = self._judged(row)

        self.assertIn("Dog", judged)
        # In the photo table of the time, not in its video table.
        self.assertNotIn("Child", judged)

    def test_each_model_has_its_own_table(self):
        row = self._row("clip_vit_b32")

        judged = self._judged(row)

        self.assertIn("Garden", judged)
        self.assertNotIn("Beach", judged)

    def test_a_photo_never_tagged_was_judged_for_nothing(self):
        row = self._row("siglip2_base", tagged=False)

        self.assertEqual(self._judged(row), [])

    def test_a_remote_model_had_no_table(self):
        row = self._row("remote:some-model")

        self.assertEqual(self._judged(row), [])
