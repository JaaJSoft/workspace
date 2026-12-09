import io
import unicodedata

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TestCase

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.files.models import File
from workspace.files.services import relocations, trash, tree
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.tests.object_storage import ObjectStorageTestCase

User = get_user_model()


def verify(*args):
    output = io.StringIO()
    call_command("verify_file_storage", *args, stdout=output)
    return output.getvalue()


@tree_layout_only
class VerifyFileStorageOnDiskTests(IsolatedMediaRootMixin, TestCase):
    """On a storage that mirrors the tree: it mirrors the rows or it does not."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="alice", password="pw")
        self.storage = File._meta.get_field("content").storage
        self.docs = tree.create_folder(self.user, "Docs")
        self.file = tree.create_file(
            self.user, "a.txt", parent=self.docs, content=ContentFile(b"a")
        )

    def verify(self, *args):
        return verify(*args)

    def test_a_tree_that_mirrors_its_rows(self):
        trashed = tree.create_folder(self.user, "Old")
        tree.create_file(self.user, "b.txt", parent=trashed, content=ContentFile(b"b"))
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(trashed)

        output = self.verify()

        self.assertIn("0 file(s) whose blob is missing", output)
        self.assertIn("0 blob(s) off their file's tree path", output)
        self.assertIn("0 blob(s) no file points at", output)
        self.assertIn("0 folder(s) without a directory", output)

    def test_a_missing_blob_fails(self):
        self.storage.delete(self.file.content.name)

        with self.assertRaises(CommandError):
            self.verify()

    def test_a_blob_no_file_points_at_is_listed(self):
        self.storage.save("files/users/alice/Docs/stray.txt", ContentFile(b"x"))

        output = self.verify()

        self.assertIn("1 blob(s) no file points at", output)
        self.assertIn("files/users/alice/Docs/stray.txt", output)

    def test_a_blob_off_its_tree_path_is_listed(self):
        self.storage.save("files/users/alice/elsewhere.txt", ContentFile(b"a"))
        File.objects.filter(pk=self.file.pk).update(
            content="files/users/alice/elsewhere.txt"
        )

        output = self.verify()

        self.assertIn("1 blob(s) off their file's tree path", output)

    def test_a_folder_without_a_directory_can_be_given_one(self):
        empty = tree.create_folder(self.user, "Empty")
        self.storage.remove_dir_if_empty("files/users/alice/Empty")

        output = self.verify("--repair")

        self.assertIn("1 folder(s) without a directory", output)
        self.assertIn(f"{empty.pk} files/users/alice/Empty", output)
        self.assertTrue(self.storage.is_dir("files/users/alice/Empty"))
        self.assertIn("0 folder(s) without a directory", self.verify())

    def test_repair_moves_a_blob_back_onto_its_tree_path(self):
        """A blob stored under a name Django rewrote, or that a rename gave
        an extension the node does not have."""
        misplaced = "files/users/alice/Docs/a_renamed.txt"
        self.storage.move(self.file.content.name, misplaced)
        File.objects.filter(pk=self.file.pk).update(content=misplaced)

        with self.captureOnCommitCallbacks(execute=True):
            output = self.verify("--repair")

        self.file.refresh_from_db()
        self.assertEqual(self.file.content.name, "files/users/alice/Docs/a.txt")
        self.assertFalse(self.storage.exists(misplaced))
        with self.file.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"a")
        self.assertIn("0 blob(s) off their file's tree path", output)

    def test_repair_leaves_a_blob_whose_tree_path_is_taken(self):
        misplaced = "files/users/alice/elsewhere.txt"
        self.storage.save(misplaced, ContentFile(b"other"))
        File.objects.filter(pk=self.file.pk).update(content=misplaced)

        output = self.verify("--repair")

        self.assertIn("1 blob(s) left off their tree path", output)
        self.file.refresh_from_db()
        self.assertEqual(self.file.content.name, misplaced)

    def test_repair_repoints_a_file_at_the_blob_on_its_tree_path(self):
        """Only the row was left behind: the blob already sits where the
        node is, and nothing else points at it."""
        File.objects.filter(pk=self.file.pk).update(
            content="files/users/alice/Docs/gone.txt"
        )

        output = self.verify("--repair")

        self.file.refresh_from_db()
        self.assertEqual(self.file.content.name, "files/users/alice/Docs/a.txt")
        self.assertIn("0 file(s) whose blob is missing", output)

    def test_repair_composes_a_name_stored_decomposed(self):
        decomposed = unicodedata.normalize("NFD", "été.txt")
        key = f"files/users/alice/Docs/{decomposed}"
        self.storage.move(self.file.content.name, key)
        File.objects.filter(pk=self.file.pk).update(
            name=decomposed, path=f"Docs/{decomposed}", content=key
        )
        self.assertIn("1 name(s) stored decomposed", self.verify())

        output = self.verify("--repair")

        self.file.refresh_from_db()
        composed = unicodedata.normalize("NFC", "été.txt")
        self.assertEqual(self.file.name, composed)
        self.assertEqual(self.file.content.name, f"files/users/alice/Docs/{composed}")
        self.assertIn("0 name(s) stored decomposed", output)

    def test_repair_settles_a_move_left_unfinished(self):
        tree.rename(self.docs, "Archive")  # the commit hook never runs
        self.assertIn("1 move(s) not finished yet", self.verify())

        output = self.verify("--repair", "--settle-after", "0")

        self.assertIn("Settled 1 unfinished move(s)", output)
        self.assertIn("0 move(s) not finished yet", output)
        self.assertIn("0 blob(s) no file points at", output)

    def test_repair_leaves_a_recent_move_alone(self):
        tree.rename(self.docs, "Archive")

        output = self.verify("--repair")

        self.assertIn("Settled 0 unfinished move(s)", output)
        self.assertIn("1 move(s) not finished yet", output)

    def test_repair_brings_what_was_copied_from_a_bucket_onto_the_tree(self):
        """A bucket keeps each blob under an opaque key and a folder nowhere:
        copied key for key, they are not where a disk expects them yet."""
        opaque = "blobs/01999999-0000-7000-8000-000000000001"
        self.storage.move(self.file.content.name, opaque)
        File.objects.filter(pk=self.file.pk).update(content=opaque)
        trashed = tree.create_file(self.user, "old.txt", content=ContentFile(b"old"))
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(trashed)
        trashed.refresh_from_db()
        in_the_trash = "blobs/01999999-0000-7000-8000-000000000002"
        self.storage.move(trashed.content.name, in_the_trash)
        File.objects.filter(pk=trashed.pk).update(content=in_the_trash)
        self.storage.delete_prefix("files/users/alice/Docs")

        with self.captureOnCommitCallbacks(execute=True):
            self.verify("--repair")

        self.file.refresh_from_db()
        trashed.refresh_from_db()
        self.assertEqual(self.file.content.name, "files/users/alice/Docs/a.txt")
        self.assertEqual(
            trashed.content.name, f"trash/users/alice/{trashed.pk}/old.txt"
        )
        output = self.verify()
        self.assertIn("0 blob(s) off their file's tree path", output)
        self.assertIn("0 folder(s) without a directory", output)
        self.assertIn("0 blob(s) no file points at", output)

    def test_repair_replaces_the_version_a_disk_kept_of_a_file_written_since(self):
        """A disk that held the tree before the instance moved to a bucket,
        and kept it: a file written in the bucket comes back under an opaque
        key, next to the older version still at its tree path."""
        opaque = "blobs/01999999-0000-7000-8000-000000000003"
        self.storage.save(opaque, ContentFile(b"written in the bucket"))
        File.objects.filter(pk=self.file.pk).update(content=opaque)

        with self.captureOnCommitCallbacks(execute=True):
            output = self.verify("--repair")

        self.file.refresh_from_db()
        self.assertEqual(self.file.content.name, "files/users/alice/Docs/a.txt")
        with self.file.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"written in the bucket")
        self.assertFalse(self.storage.exists(opaque))
        self.assertIn("0 blob(s) left off their tree path", output)
        self.assertIn("0 blob(s) off their file's tree path", output)


class VerifyFileStorageOnObjectStorageTests(ObjectStorageTestCase):
    """Under opaque keys: every row's blob is there, and no blob is nobody's."""

    def setUp(self):
        super().setUp()
        self.docs = tree.create_folder(self.user, "Docs")
        self.file = self.upload("a.txt", b"a", parent=self.docs)

    def test_a_bucket_that_holds_what_its_rows_name(self):
        trashed = tree.create_folder(self.user, "Old")
        self.upload("b.txt", b"b", parent=trashed)
        trash.soft_delete(trashed)
        tree.rename(self.docs, "Archive")
        self.written_under_the_tree_layout("legacy.txt", b"legacy")

        output = verify()

        self.assertIn("0 file(s) whose blob is missing", output)
        self.assertIn("0 blob(s) no file points at", output)
        self.assertIn("Every file's blob is in storage.", output)

    def test_the_tree_checks_do_not_apply(self):
        output = verify()

        self.assertNotIn("tree path", output)
        self.assertNotIn("without a directory", output)

    def test_a_missing_blob_fails(self):
        self.s3.delete_object(Bucket=self.bucket, Key=self.file.content.name)

        with self.assertRaises(CommandError):
            verify()

    def test_a_blob_no_file_points_at_is_listed(self):
        orphan = "blobs/01999999-0000-7000-8000-000000000000"
        self.s3.put_object(Bucket=self.bucket, Key=orphan, Body=b"x")
        self.s3.put_object(
            Bucket=self.bucket, Key="files/users/alice/stray.txt", Body=b"x"
        )

        output = verify()

        self.assertIn("2 blob(s) no file points at", output)
        self.assertIn(orphan, output)
        self.assertIn("files/users/alice/stray.txt", output)

    def test_repair_composes_a_name_and_leaves_its_blob(self):
        decomposed = unicodedata.normalize("NFD", "été.txt")
        key = self.file.content.name
        File.objects.filter(pk=self.file.pk).update(
            name=decomposed, path=f"Docs/{decomposed}"
        )
        self.assertIn("1 name(s) stored decomposed", verify())

        output = verify("--repair")

        self.file.refresh_from_db()
        self.assertEqual(self.file.name, unicodedata.normalize("NFC", "été.txt"))
        self.assertEqual(self.file.content.name, key)
        self.assertEqual(self.keys(), [key])
        self.assertIn("0 name(s) stored decomposed", output)

    def test_repair_moves_no_blob(self):
        """A blob written under the tree layout is where its row says, which
        is all the opaque layout asks of it."""
        legacy = self.written_under_the_tree_layout("legacy.txt", b"legacy")
        tree.rename(legacy, "renamed.txt")
        before = self.keys()

        verify("--repair")

        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(legacy), b"legacy")

    def test_repair_settles_a_move_left_under_the_tree_layout(self):
        self.written_under_the_tree_layout("moved.txt", b"moved")
        self.s3.put_object(
            Bucket=self.bucket, Key="files/users/alice/before.txt", Body=b"moved"
        )
        relocations.begin("files/users/alice/before.txt", "files/users/alice/moved.txt")
        self.assertIn("1 move(s) not finished yet", verify())

        output = verify("--repair", "--settle-after", "0")

        self.assertIn("Settled 1 unfinished move(s)", output)
        self.assertIn("0 move(s) not finished yet", output)
        self.assertIn("0 blob(s) no file points at", output)
