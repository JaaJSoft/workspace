"""The files module end to end on object storage (an S3 bucket, moto).

A bucket holds one key per blob, ``blobs/<uuid>``, which says nothing of the
node it belongs to. Every operation a user can run on the tree - upload,
read, rename, move, trash, restore, copy, delete, replace, a WebDAV PUT and
GET - must read back what was stored, leave the blobs it does not write where
they are, and leave no blob that no row names.

A write that replaces a blob drops the previous one when its transaction
commits: the tests that replace run their on-commit callbacks, as a request's
commit would.
"""

import base64
import io
from unittest import mock

from botocore.exceptions import ClientError
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.test import TestCase
from wsgidav.dav_error import DAVError

from workspace.common.dav.auth import clear_auth_cache
from workspace.common.storage.s3 import MIN_PART_SIZE
from workspace.common.tests.s3 import S3StoragesMixin
from workspace.common.tests.wsgi import served_in_test
from workspace.files.models import File
from workspace.files.services import disk_sync, names, trash, tree
from workspace.files.services.content_writes import (
    move_content_from,
    update_content,
)
from workspace.files.services.hard_delete import hard_delete_tree
from workspace.files.services.locking import StaleContent
from workspace.files.tests.object_storage import OPAQUE_KEY, ObjectStorageTestCase
from workspace.files.webdav.namespace import PERSONAL
from workspace.files.webdav.resources import FileResource

User = get_user_model()


def deep_folder(user):
    """A folder whose tree path is longer than the 1024 bytes a key may be."""
    parent = None
    for depth in range(5):
        parent = tree.create_folder(user, f"{depth}" + "x" * 249, parent=parent)
    return parent


class ObjectStorageFilesTests(ObjectStorageTestCase):
    def test_an_upload_gets_a_key_of_its_own(self):
        f = self.upload("doc.txt", b"hello")

        self.assertRegex(f.content.name, OPAQUE_KEY)
        self.assertEqual(self.keys(), [f.content.name])
        self.assertEqual(self.read(f), b"hello")

    def test_a_folder_holds_nothing(self):
        tree.create_folder(self.user, "Docs")

        self.assertEqual(self.keys(), [])

    def test_two_files_of_one_name_get_two_keys(self):
        docs = tree.create_folder(self.user, "Docs")

        first = self.upload("a.txt", b"first")
        second = self.upload("a.txt", b"second", parent=docs)

        self.assertNotEqual(first.content.name, second.content.name)
        self.assertEqual(self.read(first), b"first")
        self.assertEqual(self.read(second), b"second")

    def test_a_tree_deeper_than_a_key_is_long(self):
        f = self.upload("deep.txt", b"deep", parent=deep_folder(self.user))

        self.assertGreater(len(f.path.encode()), 1024)
        self.assertEqual(self.read(f), b"deep")

    def _moves_nothing(self):
        """Refuse every copy: a move on a bucket is one."""
        backend = storages["default"].backend
        return mock.patch.object(
            backend, "_copy", side_effect=AssertionError("a blob was copied")
        )

    def test_renaming_a_folder_touches_no_blob(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=docs)
        before = self.keys()

        with self._moves_nothing(), self.captureOnCommitCallbacks(execute=True):
            tree.rename(docs, "Archive")

        self.assertEqual(self.keys(), before)
        self.assertEqual(File.objects.get(pk=f.pk).path, "Archive/a.txt")
        self.assertEqual(self.read(f), b"a")

    def test_moving_a_folder_touches_no_blob(self):
        docs = tree.create_folder(self.user, "Docs")
        archive = tree.create_folder(self.user, "Archive")
        f = self.upload("a.txt", b"a", parent=docs)
        before = self.keys()

        with self._moves_nothing(), self.captureOnCommitCallbacks(execute=True):
            tree.move(docs, archive)

        self.assertEqual(self.keys(), before)
        self.assertEqual(File.objects.get(pk=f.pk).path, "Archive/Docs/a.txt")
        self.assertEqual(self.read(f), b"a")

    def test_renaming_then_moving_a_file(self):
        archive = tree.create_folder(self.user, "Archive")
        f = self.upload("a.txt", b"a")
        key = f.content.name

        with self._moves_nothing(), self.captureOnCommitCallbacks(execute=True):
            tree.rename(f, "b.txt")
            tree.move(f, archive)

        self.assertEqual(self.key_of(f), key)
        self.assertEqual(self.keys(), [key])
        self.assertEqual(self.read(f), b"a")

    def test_a_rename_rolled_back_leaves_the_blob_where_it_was(self):
        f = self.upload("a.txt", b"a")
        before = self.keys()

        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            tree.rename(f, "b.txt")
            transaction.set_rollback(True)

        self.assertEqual(File.objects.get(pk=f.pk).name, "a.txt")
        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(f), b"a")

    def test_trash_then_restore_touches_no_blob(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"a", parent=docs)
        before = self.keys()

        with self._moves_nothing(), self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(docs)
        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(f), b"a")

        docs.refresh_from_db()
        with self._moves_nothing(), self.captureOnCommitCallbacks(execute=True):
            trash.restore(docs)
        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(f), b"a")

    def test_a_file_taking_a_trashed_one_s_name_leaves_its_bytes(self):
        trashed = self.upload("a.txt", b"trashed")
        trash.soft_delete(trashed)

        live = self.upload("a.txt", b"live")

        self.assertEqual(self.read(trashed), b"trashed")
        self.assertEqual(self.read(live), b"live")

    def test_a_restore_onto_a_taken_name_keeps_both(self):
        trashed = self.upload("a.txt", b"trashed")
        trash.soft_delete(trashed)
        live = self.upload("a.txt", b"live")

        trashed.refresh_from_db()
        trash.restore(trashed)

        trashed.refresh_from_db()
        self.assertEqual(trashed.name, "a (Copy).txt")
        self.assertEqual(self.read(trashed), b"trashed")
        self.assertEqual(self.read(live), b"live")

    def test_copying_a_folder(self):
        docs = tree.create_folder(self.user, "Docs")
        original = self.upload("a.txt", b"a", parent=docs)

        copied = tree.copy(docs, None, self.user)

        copied_file = File.objects.get(parent=copied, name="a.txt")
        self.assertRegex(copied_file.content.name, OPAQUE_KEY)
        self.assertNotEqual(copied_file.content.name, original.content.name)
        self.assertEqual(self.read(copied_file), b"a")
        self.assertEqual(
            self.keys(), sorted([original.content.name, copied_file.content.name])
        )

    def test_a_hard_delete_removes_the_blobs(self):
        docs = tree.create_folder(self.user, "Docs")
        self.upload("a.txt", b"a", parent=docs)
        self.upload("b.txt", b"b", parent=tree.create_folder(self.user, "In", docs))

        hard_delete_tree(docs)

        self.assertEqual(self.keys(), [])

    def test_a_new_file_refused_its_name_leaves_no_blob(self):
        self.upload("a.txt", b"first")
        before = self.keys()

        # As for two uploads racing for one free name: both pass the check,
        # the INSERT refuses the second.
        with (
            mock.patch.object(names, "check_name_available"),
            self.assertRaises(names.NameTaken),
        ):
            self.upload("a.txt", b"second")

        self.assertEqual(self.keys(), before)

    def test_keeping_both_stores_the_bytes_once(self):
        self.upload("a.txt", b"first")

        kept = tree.create_file(
            self.user,
            "a.txt",
            content=ContentFile(b"second", name="a.txt"),
            keep_both=True,
        )

        self.assertEqual(kept.name, "a (Copy).txt")
        self.assertEqual(len(self.keys()), 2)
        self.assertEqual(self.read(kept), b"second")

    def test_the_sync_has_nothing_to_adopt(self):
        f = self.upload("doc.txt", b"kept")
        self.s3.put_object(
            Bucket=self.bucket, Key="files/users/alice/dropped.txt", Body=b"x"
        )

        level = disk_sync.sync_folder_level(self.user)
        whole = disk_sync.sync_user_tree(self.user)

        for result in (level, whole):
            self.assertEqual(set(result.counts().values()), {0})
        self.assertFalse(File.objects.filter(name="dropped.txt").exists())
        self.assertIsNone(File.objects.get(pk=f.pk).deleted_at)

    def test_the_sync_command_says_there_is_nothing_to_sync(self):
        with self.assertRaises(CommandError):
            call_command("sync_files", "--user", "alice")


class ObjectStorageContentWriteTests(ObjectStorageTestCase):
    def test_replacing_the_content_stores_a_new_blob(self):
        f = self.upload("doc.txt", b"old")
        old_key = f.content.name

        with self.captureOnCommitCallbacks(execute=True):
            update_content(f, ContentFile(b"new", name="doc.txt"), name="doc.txt")

        self.assertRegex(f.content.name, OPAQUE_KEY)
        self.assertNotEqual(f.content.name, old_key)
        self.assertEqual(self.key_of(f), f.content.name)
        self.assertEqual(self.keys(), [f.content.name])
        self.assertEqual(self.read(f), b"new")

    def test_the_replaced_blob_stays_until_the_write_commits(self):
        f = self.upload("doc.txt", b"old")
        old_key = f.content.name

        with self.captureOnCommitCallbacks() as on_commit:
            update_content(f, ContentFile(b"new", name="doc.txt"))
            self.assertIn(old_key, self.keys())

        for callback in on_commit:
            callback()
        self.assertEqual(self.keys(), [f.content.name])

    def test_a_replacement_rolled_back_keeps_the_previous_content(self):
        f = self.upload("doc.txt", b"old")
        old_key = f.content.name

        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            update_content(f, ContentFile(b"new", name="doc.txt"))
            # The request fails after the write: its transaction rolls back.
            transaction.set_rollback(True)

        self.assertEqual(self.key_of(f), old_key)
        self.assertEqual(self.read(f), b"old")

    def test_a_write_refused_for_a_stale_version_leaves_no_blob(self):
        f = self.upload("doc.txt", b"old")
        before = self.keys()

        with self.assertRaises(StaleContent):
            update_content(
                f, ContentFile(b"new", name="doc.txt"), expected_hash="0" * 64
            )

        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(f), b"old")

    def test_a_write_the_store_refuses_leaves_the_row_alone(self):
        f = self.upload("doc.txt", b"old")
        before = self.keys()
        backend = storages["files"].backend

        with (
            mock.patch.object(backend, "save", side_effect=OSError("store is down")),
            self.assertRaises(OSError),
        ):
            update_content(f, ContentFile(b"new", name="doc.txt"))

        stored = File.objects.get(pk=f.pk)
        self.assertEqual((stored.content.name, stored.size), (before[0], 3))
        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(f), b"old")

    def test_two_writes_on_the_version_they_both_read(self):
        """Both stored their bytes before either claimed the row: the second
        claim finds the version gone, and takes its own blob back."""
        f = self.upload("doc.txt", b"old")
        first, second = File.objects.get(pk=f.pk), File.objects.get(pk=f.pk)
        read = f.content_hash

        with self.captureOnCommitCallbacks(execute=True):
            update_content(
                first, ContentFile(b"first", name="doc.txt"), expected_hash=read
            )
            with self.assertRaises(StaleContent):
                update_content(
                    second, ContentFile(b"second", name="doc.txt"), expected_hash=read
                )

        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"first")

    def test_a_save_made_from_a_stale_copy_lands_in_the_renamed_file(self):
        docs = tree.create_folder(self.user, "Docs")
        f = self.upload("a.txt", b"old", parent=docs)
        loaded = File.objects.get(pk=f.pk)
        tree.rename(docs, "Archive")
        tree.rename(File.objects.get(pk=f.pk), "b.txt")

        with self.captureOnCommitCallbacks(execute=True):
            update_content(
                loaded, ContentFile(b"new", name="a.txt"), acting_user=self.user
            )

        f.refresh_from_db()
        self.assertEqual(f.path, "Archive/b.txt")
        self.assertEqual(self.read(f), b"new")
        self.assertEqual(self.keys(), [f.content.name])

    def test_a_write_to_a_trashed_file(self):
        f = self.upload("doc.txt", b"old")
        trash.soft_delete(f)
        f.refresh_from_db()

        with self.captureOnCommitCallbacks(execute=True):
            update_content(f, ContentFile(b"new", name="doc.txt"))

        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"new")

    def test_a_move_onto_a_file_hands_it_the_blob(self):
        target = self.upload("report.txt", b"in place")
        source = self.upload(
            "draft.txt", b"moved", parent=tree.create_folder(self.user, "Drafts")
        )
        source_pk, moved_key = source.pk, source.content.name

        with self._no_copy(), self.captureOnCommitCallbacks(execute=True):
            move_content_from(target, source, acting_user=self.user)

        self.assertFalse(File.objects.filter(pk=source_pk).exists())
        self.assertEqual(self.key_of(target), moved_key)
        self.assertEqual(self.keys(), [moved_key])
        self.assertEqual(self.read(target), b"moved")

    def test_a_move_onto_a_file_takes_what_the_source_holds_now(self):
        """The caller loaded the source before a write gave it another blob,
        and dropped the one that copy names."""
        target = self.upload("report.txt", b"in place")
        source = self.upload(
            "draft.txt", b"first", parent=tree.create_folder(self.user, "Drafts")
        )
        loaded = File.objects.get(pk=source.pk)
        with self.captureOnCommitCallbacks(execute=True):
            update_content(source, ContentFile(b"second", name="draft.txt"))

        with self.captureOnCommitCallbacks(execute=True):
            move_content_from(target, loaded, acting_user=self.user)

        self.assertEqual(self.read(target), b"second")
        self.assertEqual(
            (target.content_hash, target.size), (source.content_hash, source.size)
        )
        self.assertEqual(self.keys(), [self.key_of(target)])

    def test_a_move_onto_a_file_from_a_source_gone_meanwhile_is_refused(self):
        target = self.upload("report.txt", b"in place")
        source = self.upload(
            "draft.txt", b"moved", parent=tree.create_folder(self.user, "Drafts")
        )
        loaded = File.objects.get(pk=source.pk)
        hard_delete_tree(source)

        with self.assertRaises(StaleContent):
            move_content_from(target, loaded, acting_user=self.user)

        self.assertEqual(self.read(target), b"in place")
        self.assertEqual(self.keys(), [self.key_of(target)])

    def test_a_move_onto_a_file_rolled_back_keeps_both(self):
        target = self.upload("report.txt", b"in place")
        source = self.upload(
            "draft.txt", b"moved", parent=tree.create_folder(self.user, "Drafts")
        )
        source_pk = source.pk
        before = self.keys()

        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            move_content_from(target, source, acting_user=self.user)
            transaction.set_rollback(True)

        self.assertEqual(self.keys(), before)
        self.assertEqual(self.read(target), b"in place")
        self.assertEqual(self.read(File.objects.get(pk=source_pk)), b"moved")

    def _no_copy(self):
        backend = storages["default"].backend
        return mock.patch.object(
            backend, "_copy", side_effect=AssertionError("a blob was copied")
        )


class TreeLayoutBlobsOnObjectStorageTests(ObjectStorageTestCase):
    """A bucket filled from a disk (``copy_blobs``) holds the disk's keys.

    A blob is read where its row says, so the copy needs no conversion: those
    blobs stay at their tree paths, are never moved, and go when their row is
    deleted or written again.
    """

    def test_it_is_read_where_it_is(self):
        f = self.written_under_the_tree_layout("old.txt", b"old")

        self.assertEqual(self.read(f), b"old")

    def test_a_rename_leaves_it_at_its_old_path(self):
        f = self.written_under_the_tree_layout("old.txt", b"old")

        with self.captureOnCommitCallbacks(execute=True):
            tree.rename(f, "new.txt")

        self.assertEqual(self.keys(), ["files/users/alice/old.txt"])
        self.assertEqual(self.read(f), b"old")

    def test_trashing_it_leaves_it_at_its_old_path(self):
        f = self.written_under_the_tree_layout("old.txt", b"old")

        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(f)

        self.assertEqual(self.keys(), ["files/users/alice/old.txt"])
        self.assertEqual(self.read(f), b"old")

    def test_a_write_gives_it_an_opaque_key(self):
        f = self.written_under_the_tree_layout("old.txt", b"old")

        with self.captureOnCommitCallbacks(execute=True):
            update_content(f, ContentFile(b"new", name="old.txt"))

        self.assertRegex(self.key_of(f), OPAQUE_KEY)
        self.assertEqual(self.keys(), [self.key_of(f)])
        self.assertEqual(self.read(f), b"new")

    def test_deleting_it_drops_its_blob(self):
        f = self.written_under_the_tree_layout("old.txt", b"old")

        hard_delete_tree(f)

        self.assertEqual(self.keys(), [])

    def test_a_new_file_of_its_old_name_does_not_replace_it(self):
        f = self.written_under_the_tree_layout("a.txt", b"old")
        tree.rename(f, "b.txt")

        new = self.upload("a.txt", b"new")

        self.assertEqual(self.read(f), b"old")
        self.assertEqual(self.read(new), b"new")

    def test_deleting_a_folder_leaves_what_sits_at_its_tree_path(self):
        """A folder renamed since left its blobs under its old name, which
        another folder can take: that one's deletion must not reach them."""
        first = tree.create_folder(self.user, "Docs")
        kept = self.written_under_the_tree_layout("a.txt", b"kept", parent=first)
        tree.rename(first, "Archive")
        second = tree.create_folder(self.user, "Docs")

        hard_delete_tree(second)

        self.assertEqual(self.keys(), ["files/users/alice/Docs/a.txt"])
        self.assertEqual(self.read(kept), b"kept")


class ObjectStorageWebDavTests(S3StoragesMixin, TestCase):
    # The smallest part S3 allows, so a large PUT is a multipart upload.
    s3_options = {"part_size": MIN_PART_SIZE}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from workspace.files.webdav.app import create_webdav_app

        cls._app = served_in_test(create_webdav_app())

    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)
        # DAV logins are cached per username and password, which tests reuse:
        # a cached login from an earlier test names a user it rolled back.
        clear_auth_cache()
        self.user = User.objects.create_user(username="davs3", password="pass123")

    def dav(self, method, path, body=b""):
        credentials = base64.b64encode(b"davs3:pass123").decode()
        environ = {
            "REQUEST_METHOD": method,
            "SCRIPT_NAME": "/dav",
            "PATH_INFO": path,
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "HTTP_HOST": "testserver",
            "HTTP_AUTHORIZATION": f"Basic {credentials}",
            "wsgi.input": io.BytesIO(body),
            "wsgi.errors": io.BytesIO(),
            "wsgi.url_scheme": "http",
            "CONTENT_LENGTH": str(len(body)),
        }
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = int(status.split(" ", 1)[0])

        # A request commits what it wrote: the blob a PUT replaced goes then.
        with self.captureOnCommitCallbacks(execute=True):
            result = self._app(environ, start_response)
            payload = b"".join(result)
            if hasattr(result, "close"):
                result.close()
        return captured["status"], payload

    def test_put_then_get(self):
        status, _ = self.dav("PUT", f"/{PERSONAL}/notes.txt", b"through webdav")
        self.assertEqual(status, 201)

        status, body = self.dav("GET", f"/{PERSONAL}/notes.txt")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"through webdav")
        self.assertEqual(self.keys(), [File.objects.get().content.name])
        self.assertRegex(self.keys()[0], OPAQUE_KEY)

    def test_an_overwrite_replaces_the_blob(self):
        self.dav("PUT", f"/{PERSONAL}/notes.txt", b"first")
        first_key = File.objects.get().content.name

        status, _ = self.dav("PUT", f"/{PERSONAL}/notes.txt", b"second version")
        self.assertIn(status, (200, 204))

        _, body = self.dav("GET", f"/{PERSONAL}/notes.txt")
        self.assertEqual(body, b"second version")
        self.assertNotEqual(File.objects.get().content.name, first_key)
        self.assertEqual(self.keys(), [File.objects.get().content.name])
        self.assertEqual(
            self.s3.list_multipart_uploads(Bucket=self.bucket).get("Uploads", []), []
        )

    def _resource(self, path, file_obj):
        environ = {
            "REQUEST_METHOD": "PUT",
            "SCRIPT_NAME": "",
            "PATH_INFO": path,
            "wsgi.input": io.BytesIO(b""),
            "wsgidav.provider": None,
            "workspace.user": self.user,
        }
        return FileResource(path, environ, file_obj)

    def test_an_upload_the_file_was_moved_under_is_refused(self):
        """The client wrote to the path the file had when the PUT began,
        which names nothing any more."""
        docs = tree.create_folder(self.user, "Docs")
        f = tree.create_file(
            self.user, "a.txt", parent=docs, content=ContentFile(b"old", name="a.txt")
        )
        before = self.keys()
        resource = self._resource("/Docs/a.txt", f)
        buf = resource.begin_write()
        buf.write(b"new")
        buf.close()
        tree.rename(docs, "Archive")

        with self.assertRaises(DAVError) as refused:
            resource.end_write(with_errors=False)

        self.assertEqual(refused.exception.value, 409)
        f.refresh_from_db()
        with f.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"old")
        self.assertEqual(self.keys(), before)

    def test_an_upload_whose_file_was_trashed_meanwhile_is_refused(self):
        f = tree.create_file(
            self.user, "a.txt", content=ContentFile(b"old", name="a.txt")
        )
        before = self.keys()
        resource = self._resource("/a.txt", f)
        buf = resource.begin_write()
        buf.write(b"new")
        buf.close()
        trash.soft_delete(File.objects.get(pk=f.pk), acting_user=self.user)

        with self.assertRaises(DAVError) as refused:
            resource.end_write(with_errors=False)

        self.assertEqual(refused.exception.value, 409)
        self.assertEqual(self.keys(), before)
        f.refresh_from_db()
        with f.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"old")

    def test_a_database_error_before_the_publish_leaves_no_blob(self):
        f = tree.create_file(
            self.user, "a.txt", content=ContentFile(b"old", name="a.txt")
        )
        before = self.keys()
        resource = self._resource("/a.txt", f)
        buf = resource.begin_write()
        buf.write(b"new")
        buf.close()

        with (
            mock.patch(
                "workspace.files.webdav.resources.replace_content_storage",
                side_effect=DatabaseError("the database went away"),
            ),
            self.assertRaises(DatabaseError),
        ):
            resource.end_write(with_errors=False)

        self.assertEqual(self.keys(), before)
        self.assertEqual(
            self.s3.list_multipart_uploads(Bucket=self.bucket).get("Uploads", []), []
        )

    def test_a_new_file_refused_because_its_folder_moved_leaves_nothing(self):
        docs = tree.create_folder(self.user, "Docs")
        # The empty row a PUT of a new file creates before its first byte.
        placeholder = tree.create_file(self.user, "a.txt", parent=docs)
        resource = self._resource("/Docs/a.txt", placeholder)
        buf = resource.begin_write()
        buf.write(b"new")
        buf.close()
        tree.rename(docs, "Archive")

        with self.assertRaises(DAVError) as refused:
            resource.end_write(with_errors=False)

        self.assertEqual(refused.exception.value, 409)
        self.assertFalse(File.objects.filter(pk=placeholder.pk).exists())
        self.assertEqual(self.keys(), [])

    def test_an_overwrite_the_store_fails_to_complete_keeps_nothing_open(self):
        """wsgidav calls end_write once: an upload the store refused to
        complete would stay open in the bucket, holding its parts."""
        self.dav("PUT", f"/{PERSONAL}/notes.txt", b"first")
        before = self.keys()
        refused = ClientError(
            {
                "Error": {"Code": "InternalError"},
                "ResponseMetadata": {"HTTPStatusCode": 500},
            },
            "CompleteMultipartUpload",
        )

        with mock.patch.object(
            storages["files"].backend.client,
            "complete_multipart_upload",
            side_effect=refused,
        ):
            status, _ = self.dav(
                "PUT", f"/{PERSONAL}/notes.txt", b"x" * (MIN_PART_SIZE + 1)
            )

        self.assertEqual(status, 500)
        self.assertEqual(
            self.s3.list_multipart_uploads(Bucket=self.bucket).get("Uploads", []), []
        )
        self.assertEqual(self.keys(), before)
        _, body = self.dav("GET", f"/{PERSONAL}/notes.txt")
        self.assertEqual(body, b"first")
