"""Emptying the trash deletes in bounded batches, never the whole tree at once.

``File`` has ``pre_delete`` receivers, so the delete collector loads every row
it deletes (and every descendant the cascade reaches) before the first
``DELETE``. The peak number of rows it holds is what these tests pin: the
receivers below see a batch's ``pre_delete`` signals all fire before any of
its ``post_delete`` ones.
"""

from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db.models.signals import post_delete, pre_delete
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files import tasks as files_tasks
from workspace.files.models import File
from workspace.files.services import trash, tree
from workspace.files.services.hard_delete import hard_delete_tree
from workspace.files.services.trash_paths import trash_dir
from workspace.files.tasks import purge_trash
from workspace.files.tests.operations import outcome_of, run_operation

User = get_user_model()

BATCH_SIZE = 25


@contextmanager
def collector_peak():
    """Yield a dict whose ``peak`` is the most File rows held by one collector."""
    state = {"pending": 0, "peak": 0}

    def on_pre_delete(sender, **kwargs):
        state["pending"] += 1
        state["peak"] = max(state["peak"], state["pending"])

    def on_post_delete(sender, **kwargs):
        state["pending"] -= 1

    pre_delete.connect(on_pre_delete, sender=File, weak=False)
    post_delete.connect(on_post_delete, sender=File, weak=False)
    try:
        yield state
    finally:
        pre_delete.disconnect(on_pre_delete, sender=File)
        post_delete.disconnect(on_post_delete, sender=File)


@mock.patch("workspace.files.services.hard_delete.HARD_DELETE_BATCH_SIZE", BATCH_SIZE)
class HardDeleteBatchingTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="purger", password="pass")
        self.client.force_authenticate(user=self.user)

    def _build_tree(self, name="Big"):
        """A trashed folder holding 110 rows over three levels, with blobs."""
        root = tree.create_folder(self.user, name)
        for i in range(5):
            sub = tree.create_folder(self.user, f"sub{i}", root)
            deep = tree.create_folder(self.user, "deep", sub)
            for parent in (sub, deep):
                for j in range(10):
                    tree.create_file(
                        self.user,
                        f"f{j}.txt",
                        parent,
                        content=ContentFile(b"bytes", name=f"f{j}.txt"),
                    )
        trash.soft_delete(root, acting_user=self.user)
        root.refresh_from_db()
        return root

    def _trash_dir_on_disk(self, root):
        return trash_dir(root)

    def _blobs(self):
        files = File.objects.filter(owner=self.user).with_blob()
        return list(files.values_list("content", flat=True))

    def test_emptying_the_trash_deletes_in_bounded_batches(self):
        root = self._build_tree()
        tree_size = File.objects.filter(owner=self.user).count()
        self.assertEqual(tree_size, 111)
        blobs = self._blobs()
        self.assertTrue(all(default_storage.is_file(blob) for blob in blobs))

        with collector_peak() as state:
            response = run_operation(self.client, "empty_trash")

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertLessEqual(state["peak"], BATCH_SIZE)
        self.assertFalse(File.objects.filter(owner=self.user).exists())
        self.assertFalse(any(default_storage.exists(blob) for blob in blobs))
        self.assertFalse(default_storage.exists(self._trash_dir_on_disk(root)))

    def test_a_level_wider_than_one_statement_binds(self):
        parameter_limit = 60
        root = tree.create_folder(self.user, "Wide")
        for index in range(parameter_limit + 20):
            sub = tree.create_folder(self.user, f"sub{index}", root)
            tree.create_folder(self.user, "deep", sub)

        with sqlite_parameter_limit(parameter_limit):
            hard_delete_tree(root)

        self.assertFalse(File.objects.filter(owner=self.user).exists())

    def test_retention_clean_leaves_recent_trash_alone(self):
        old = self._build_tree("Old")
        File.objects.filter(owner=self.user).update(
            deleted_at=timezone.now() - timedelta(days=90)
        )
        recent = self._build_tree("Recent")

        with collector_peak() as state:
            result = purge_trash.apply().get()

        self.assertEqual(result["files_deleted"] + result["folders_deleted"], 111)
        self.assertLessEqual(state["peak"], BATCH_SIZE)
        self.assertFalse(File.objects.filter(pk=old.pk).exists())
        self.assertEqual(File.objects.filter(owner=self.user).count(), 111)
        self.assertTrue(File.objects.filter(pk=recent.pk).exists())

    def test_purging_a_folder_deletes_its_subtree_in_bounded_batches(self):
        root = self._build_tree()

        with collector_peak() as state:
            response = run_operation(self.client, "purge", [root])

        self.assertEqual(outcome_of(response), ({"done": 1}, []))
        self.assertLessEqual(state["peak"], BATCH_SIZE)
        self.assertFalse(File.objects.filter(owner=self.user).exists())
        self.assertFalse(default_storage.exists(self._trash_dir_on_disk(root)))

    def test_purging_a_folder_spares_a_trashed_folder_with_the_same_path(self):
        first = tree.create_folder(self.user, "Docs")
        tree.create_file(self.user, "a.txt", first)
        trash.soft_delete(first, acting_user=self.user)
        second = tree.create_folder(self.user, "Docs")
        kept = tree.create_file(self.user, "b.txt", second)
        trash.soft_delete(second, acting_user=self.user)

        hard_delete_tree(first)

        self.assertFalse(File.objects.filter(pk=first.pk).exists())
        self.assertTrue(File.objects.filter(pk=second.pk).exists())
        self.assertTrue(File.objects.filter(pk=kept.pk).exists())

    @override_settings(TRASH_RETENTION_DAYS=30)
    def test_retention_task_deletes_in_bounded_batches(self):
        self._build_tree()
        File.objects.filter(owner=self.user).update(
            deleted_at=timezone.now() - timedelta(days=45)
        )

        with collector_peak() as state:
            result = files_tasks.purge_trash.run()

        self.assertEqual(result["folders_deleted"], 11)
        self.assertEqual(result["files_deleted"], 100)
        self.assertLessEqual(state["peak"], BATCH_SIZE)
        self.assertFalse(File.objects.filter(owner=self.user).exists())

    def test_retention_command_deletes_in_bounded_batches(self):
        old = self._build_tree("Old")
        File.objects.filter(owner=self.user).update(
            deleted_at=timezone.now() - timedelta(days=45)
        )
        recent = self._build_tree("Recent")

        with collector_peak() as state:
            call_command("purge_trash", days=30, stdout=StringIO())

        self.assertLessEqual(state["peak"], BATCH_SIZE)
        self.assertFalse(File.objects.filter(pk=old.pk).exists())
        self.assertFalse(default_storage.exists(self._trash_dir_on_disk(old)))
        self.assertEqual(File.objects.filter(owner=self.user).count(), 111)
        self.assertTrue(File.objects.filter(pk=recent.pk).exists())


@mock.patch("workspace.files.services.hard_delete.HARD_DELETE_BATCH_SIZE", 1)
class PurgeSparesARestoreTests(APITestCase):
    def test_a_file_restored_while_the_trash_is_purged_is_kept(self):
        user = User.objects.create_user(username="restorer", password="pass")
        first = tree.create_file(user, "first-to-go.txt")
        restored = tree.create_file(user, "kept.txt")
        for node in (first, restored):
            trash.soft_delete(node, acting_user=user)
        File.objects.filter(owner=user).update(
            deleted_at=timezone.now() - timedelta(days=45)
        )

        # The restore lands after the purge read its keys, between two batches.
        def restore_during_purge(sender, instance, **kwargs):
            if instance.pk == first.pk:
                File.objects.filter(pk=restored.pk).update(deleted_at=None)

        pre_delete.connect(restore_during_purge, sender=File, weak=False)
        try:
            call_command("purge_trash", days=30, stdout=StringIO())
        finally:
            pre_delete.disconnect(restore_during_purge, sender=File)

        self.assertFalse(File.objects.filter(pk=first.pk).exists())
        self.assertTrue(File.objects.filter(pk=restored.pk).exists())
