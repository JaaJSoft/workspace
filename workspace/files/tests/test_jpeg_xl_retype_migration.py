"""The data migration that retypes JPEG XL images detection did not recognize."""

import importlib
import io

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from workspace.common.tests.migrations import schema_editor_stub
from workspace.files.models import File, ProcessingFailure
from workspace.files.services import tree
from workspace.files.tests.rasters import jxl_bytes

migration = importlib.import_module("workspace.files.migrations.0083_retype_jpeg_xl")

User = get_user_model()


class RetypeJpegXlTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="retypejxl", password="x")

    def _stored_as(self, name, data, file_type="unknown", category="unknown"):
        """A file as the old detection left it."""
        file_obj = tree.create_file(
            owner=self.user, name=name, content=ContentFile(data, name=name)
        )
        File.objects.filter(pk=file_obj.pk).update(
            type=file_type,
            category=category,
            mime_type="application/octet-stream",
            has_thumbnail=False,
        )
        return file_obj

    def _migrate(self):
        migration.retype_jpeg_xl(apps, schema_editor_stub())

    def _typed(self, file_obj):
        return (
            File.objects.filter(pk=file_obj.pk)
            .values_list("type", "category", "mime_type")
            .get()
        )

    def test_a_bare_codestream_stored_as_unknown_becomes_a_jpeg_xl(self):
        jxl = self._stored_as("IMG_0001.jxl", jxl_bytes())

        self._migrate()

        self.assertEqual(self._typed(jxl), ("jxl", "image", "image/jxl"))

    def test_a_container_stored_as_an_archive_becomes_a_jpeg_xl(self):
        jxl = self._stored_as(
            "IMG_0002.JXL",
            jxl_bytes(container=True),
            file_type="ace",
            category="archive",
        )

        self._migrate()

        self.assertEqual(self._typed(jxl), ("jxl", "image", "image/jxl"))

    def test_another_file_named_jxl_keeps_its_type(self):
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30), "red").save(buffer, format="PNG")
        png = self._stored_as("scan.jxl", buffer.getvalue(), file_type="png")

        self._migrate()

        self.assertEqual(File.objects.get(pk=png.pk).type, "png")

    def test_processing_failures_are_dropped(self):
        jxl = self._stored_as("IMG_0003.jxl", jxl_bytes())
        ProcessingFailure.objects.create(
            file=jxl,
            processor="thumbnails",
            attempts=3,
            last_attempt_at=timezone.now(),
        )

        self._migrate()

        self.assertFalse(ProcessingFailure.objects.filter(file=jxl).exists())
