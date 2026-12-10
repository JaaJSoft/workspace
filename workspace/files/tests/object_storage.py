"""A base for the tests of files kept in a bucket (moto), under opaque keys."""

import re

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase

from workspace.common.tests.s3 import S3StoragesMixin
from workspace.common.uuids import UUID_PATTERN
from workspace.files.models import File
from workspace.files.services import tree

OPAQUE_KEY = re.compile(rf"blobs/{UUID_PATTERN}")


class ObjectStorageTestCase(S3StoragesMixin, TestCase):
    username = "alice"

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username=self.username, password="pw"
        )

    def upload(self, name, data, parent=None):
        return tree.create_file(
            self.user, name, parent=parent, content=ContentFile(data, name=name)
        )

    def read(self, file_obj):
        file_obj.refresh_from_db()
        with file_obj.content.open("rb") as handle:
            return handle.read()

    def key_of(self, file_obj):
        return File.objects.get(pk=file_obj.pk).content.name

    def written_under_the_tree_layout(self, name, data, parent=None):
        """A file as a bucket filled from a disk holds it: at its tree path."""
        path = "/".join(filter(None, [parent.path if parent else "", name]))
        key = f"files/users/{self.username}/{path}"
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data)
        return tree.register_disk_file(self.user, name, parent, key, size=len(data))
