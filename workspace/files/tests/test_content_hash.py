"""Content hashing: computed on every write path, drives duplicate detection."""

import hashlib
import uuid
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare
from workspace.files.services import disk_sync, trash, tree
from workspace.files.services.content_hash import (
    find_duplicates,
    hash_storage_file,
    hash_stream,
    pending_hash_qs,
    refresh_content_hash,
)
from workspace.files.services.content_writes import (
    replace_content_storage,
    update_content,
)
from workspace.files.services.processors import get_processor
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.webdav.resources import FileResource

from .catch_up import run_catch_up
from .test_webdav import _make_environ

User = get_user_model()

HELLO = b"hello world"
HELLO_SHA256 = hashlib.sha256(HELLO).hexdigest()


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


class HashStreamTests(TestCase):
    def test_hashes_whole_django_file_and_restores_position(self):
        stream = ContentFile(HELLO, name="hello.txt")
        stream.seek(3)
        self.assertEqual(hash_stream(stream), HELLO_SHA256)
        self.assertEqual(stream.tell(), 3)

    def test_hashes_raw_stream_from_the_start(self):
        stream = BytesIO(HELLO)
        stream.seek(5)
        self.assertEqual(hash_stream(stream), HELLO_SHA256)
        self.assertEqual(stream.tell(), 5)

    def test_hash_storage_file(self):
        path = default_storage.save("hash-test/hello.txt", ContentFile(HELLO))
        try:
            self.assertEqual(hash_storage_file(default_storage, path), HELLO_SHA256)
        finally:
            default_storage.delete(path)


class WritePathHashTests(TestCase):
    """Every path that writes bytes into a File row leaves the matching hash."""

    def setUp(self):
        self.user = User.objects.create_user(username="hasher", password="pass")

    def test_create_file_hashes_uploaded_content(self):
        f = tree.create_file(
            self.user, "hello.txt", content=ContentFile(HELLO, name="hello.txt")
        )
        self.assertEqual(f.content_hash, HELLO_SHA256)
        # The blob itself was still written in full.
        with f.content.open("rb") as fh:
            self.assertEqual(fh.read(), HELLO)

    def test_create_file_without_content_has_no_hash(self):
        f = tree.create_file(self.user, "empty.txt")
        self.assertEqual(f.content_hash, "")

    def test_folder_has_no_hash(self):
        folder = tree.create_folder(self.user, "Docs")
        self.assertEqual(folder.content_hash, "")

    def test_update_content_refreshes_hash(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        update_content(
            f, ContentFile(b"edited", name="note.txt"), acting_user=self.user
        )
        f.refresh_from_db()
        self.assertEqual(f.content_hash, _sha256(b"edited"))

    def test_replace_content_storage_stores_the_streamed_hash(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        replace_content_storage(
            f,
            storage_path=f.content.name,
            size=6,
            content_hash=_sha256(b"edited"),
            acting_user=self.user,
        )
        f.refresh_from_db()
        self.assertEqual(f.content_hash, _sha256(b"edited"))

    def test_copy_carries_the_source_hash(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        folder = tree.create_folder(self.user, "Copies")
        copied = tree.copy(f, folder, self.user, acting_user=self.user)
        self.assertEqual(copied.content_hash, HELLO_SHA256)

    def test_copy_of_a_legacy_row_computes_the_hash(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        File.objects.filter(pk=f.pk).update(content_hash="")
        f.refresh_from_db()
        folder = tree.create_folder(self.user, "Copies")
        copied = tree.copy(f, folder, self.user, acting_user=self.user)
        self.assertEqual(copied.content_hash, HELLO_SHA256)

    def test_register_disk_file_hashes_the_blob(self):
        path = default_storage.save("hash-test/on-disk.txt", ContentFile(HELLO))
        try:
            f = tree.register_disk_file(
                self.user, "on-disk.txt", None, path, size=len(HELLO)
            )
            self.assertEqual(f.content_hash, HELLO_SHA256)
        finally:
            default_storage.delete(path)

    def test_register_disk_file_survives_a_missing_blob(self):
        f = tree.register_disk_file(
            self.user, "ghost.txt", None, "hash-test/ghost.txt", size=None
        )
        self.assertEqual(f.content_hash, "")


class WebDavHashTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="davhash", password="pass")
        self.file = tree.create_file(
            self.user, "test.txt", content=ContentFile(HELLO, name="test.txt")
        )
        self.res = FileResource("/test.txt", _make_environ(user=self.user), self.file)

    def test_put_hashes_in_the_write_pass(self):
        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"new ")
        buf.write(b"content")
        buf.close()
        self.res.end_write(with_errors=False)

        self.file.refresh_from_db()
        self.assertEqual(self.file.content_hash, _sha256(b"new content"))


@tree_layout_only
class SyncHashTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="synchash", password="pass")

    def test_disk_synced_files_are_hashed(self):
        default_storage.replace(
            f"files/users/{self.user.username}/found.txt", ContentFile(HELLO)
        )

        disk_sync.sync_user_tree(self.user)

        f = File.objects.get(owner=self.user, name="found.txt")
        self.assertEqual(f.content_hash, HELLO_SHA256)


class FindDuplicatesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.other = User.objects.create_user(username="bob", password="pass")
        self.group = Group.objects.create(name="Marketing")
        self.user.groups.add(self.group)
        self.other.groups.add(self.group)
        self.group_root = tree.create_folder(
            self.user, "Marketing Files", group=self.group
        )

    def _upload(self, owner, name, data=HELLO, parent=None):
        return tree.create_file(
            owner, name, parent=parent, content=ContentFile(data, name=name)
        )

    def test_finds_own_personal_file_with_same_content(self):
        folder = tree.create_folder(self.user, "Docs")
        existing = self._upload(self.user, "a.txt", parent=folder)
        new = self._upload(self.user, "b.txt")
        self.assertEqual(list(find_duplicates(new)), [existing])

    def test_excludes_itself_and_different_content(self):
        self._upload(self.user, "other.txt", data=b"different")
        new = self._upload(self.user, "b.txt")
        self.assertEqual(list(find_duplicates(new)), [])

    def test_never_reveals_another_users_file(self):
        self._upload(self.other, "secret.txt")
        new = self._upload(self.user, "b.txt")
        self.assertEqual(list(find_duplicates(new)), [])

    def test_ignores_trashed_files(self):
        existing = self._upload(self.user, "a.txt")
        trash.soft_delete(existing, acting_user=self.user)
        new = self._upload(self.user, "b.txt")
        self.assertEqual(list(find_duplicates(new)), [])

    def test_group_upload_matches_the_same_group_only(self):
        # A personal file and another group's file don't count...
        self._upload(self.user, "personal.txt")
        other_group = Group.objects.create(name="Sales")
        self.user.groups.add(other_group)
        other_root = tree.create_folder(self.user, "Sales Files", group=other_group)
        self._upload(self.user, "sales.txt", parent=other_root)
        # ...but a teammate's file in the same group folder does.
        teammate = self._upload(self.other, "shared.txt", parent=self.group_root)

        new = self._upload(self.user, "new.txt", parent=self.group_root)
        self.assertEqual(list(find_duplicates(new)), [teammate])

    def test_personal_upload_ignores_group_files(self):
        self._upload(self.user, "shared.txt", parent=self.group_root)
        new = self._upload(self.user, "new.txt")
        self.assertEqual(list(find_duplicates(new)), [])

    def test_row_without_hash_has_no_duplicates(self):
        self._upload(self.user, "a.txt")
        new = tree.create_file(self.user, "empty.txt")
        self.assertEqual(list(find_duplicates(new)), [])

    def test_same_hash_but_different_size_is_not_a_duplicate(self):
        # A hash collision, or a hash left stale by a blob rewrite, must not
        # report a file of another size as the same content.
        existing = self._upload(self.user, "a.txt")
        File.objects.filter(pk=existing.pk).update(size=existing.size + 1)
        new = self._upload(self.user, "b.txt")
        self.assertEqual(list(find_duplicates(new)), [])


class DuplicatesApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pass")
        self.other = User.objects.create_user(username="bob", password="pass")
        self.client.force_authenticate(user=self.user)

    def _post(self, name, data=HELLO, parent=None):
        payload = {
            "name": name,
            "node_type": "file",
            "file": SimpleUploadedFile(name, data),
        }
        if parent is not None:
            payload["parent"] = str(parent.uuid)
        return self.client.post("/api/v1/files", payload, format="multipart")

    def _duplicates(self, file_uuid):
        return self.client.get(f"/api/v1/files/{file_uuid}/duplicates")

    def test_first_upload_has_no_duplicates(self):
        response = self._post("a.txt")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["content_hash"], HELLO_SHA256)
        duplicates = self._duplicates(response.data["uuid"])
        self.assertEqual(duplicates.status_code, 200)
        self.assertEqual(duplicates.json(), [])

    def test_second_upload_of_identical_content_reads_where_the_first_lives(self):
        folder = tree.create_folder(self.user, "Docs")
        first = self._post("a.txt", parent=folder)
        second = self._post("copy.txt")
        self.assertEqual(second.status_code, 201, second.content)
        (copy,) = self._duplicates(second.data["uuid"]).json()
        self.assertEqual(
            copy, self.client.get(f"/api/v1/files/{first.data['uuid']}").json()
        )
        self.assertEqual(
            (copy["name"], copy["path"], copy["parent"]),
            ("a.txt", "Docs/a.txt", {"uuid": str(folder.uuid), "name": "Docs"}),
        )
        # Never deduplicated silently: both rows exist with their own blob.
        rows = File.objects.filter(owner=self.user, node_type=File.NodeType.FILE)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(len({r.content.name for r in rows}), 2)

    def test_another_users_identical_file_is_not_revealed(self):
        tree.create_file(
            self.other, "secret.txt", content=ContentFile(HELLO, name="secret.txt")
        )
        response = self._post("a.txt")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self._duplicates(response.data["uuid"]).json(), [])

    def test_a_trashed_copy_is_not_a_duplicate(self):
        first = self._post("a.txt")
        second = self._post("copy.txt")
        trash.soft_delete(File.objects.get(pk=first.data["uuid"]))
        self.assertEqual(self._duplicates(second.data["uuid"]).json(), [])

    def test_someone_a_file_is_shared_with_reads_only_the_copies_they_can_open(self):
        # Both copies sit in alice's files; bob opens one of them alone.
        kept = self._post("kept.txt")
        shared = self._post("shared.txt")
        FileShare.objects.create(
            file_id=shared.data["uuid"], shared_by=self.user, shared_with=self.other
        )
        self.client.force_authenticate(user=self.other)

        self.assertEqual(self._duplicates(shared.data["uuid"]).json(), [])

        FileShare.objects.create(
            file_id=kept.data["uuid"], shared_by=self.user, shared_with=self.other
        )
        (copy,) = self._duplicates(shared.data["uuid"]).json()
        self.assertEqual(copy["uuid"], kept.data["uuid"])
        self.assertEqual((copy["path"], copy["parent"]), ("kept.txt", None))

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        theirs = tree.create_file(
            self.other, "secret.txt", content=ContentFile(HELLO, name="secret.txt")
        )
        hidden = self._duplicates(theirs.uuid)
        absent = self._duplicates(uuid.uuid4())
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )

    def test_content_update_refreshes_hash(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        response = self.client.put(
            f"/api/v1/files/{f.uuid}/content", data=b"edited", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["content_hash"], _sha256(b"edited"))
        f.refresh_from_db()
        self.assertEqual(f.content_hash, _sha256(b"edited"))

    def test_an_emptied_file_takes_the_hash_of_no_bytes(self):
        f = tree.create_file(
            self.user, "note.txt", content=ContentFile(HELLO, name="note.txt")
        )
        response = self.client.put(
            f"/api/v1/files/{f.uuid}/content", data=b"", content_type="text/plain"
        )
        self.assertEqual(response.status_code, 200, response.content)
        f.refresh_from_db()
        self.assertEqual(f.content_hash, _sha256(b""))
        self.assertEqual(f.size, 0)


class ContentHashCatchUpTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="backfill", password="pass")

    def _legacy_file(self, name, data):
        f = tree.create_file(self.user, name, content=ContentFile(data, name=name))
        File.objects.filter(pk=f.pk).update(content_hash="")
        f.refresh_from_db()
        return f

    def test_registered_with_the_catch_up(self):
        self.assertIs(get_processor("content_hash").process, refresh_content_hash)

    def test_fills_missing_hashes_from_storage(self):
        f = self._legacy_file("old.txt", HELLO)

        self.assertEqual(run_catch_up("content_hash"), 1)
        f.refresh_from_db()
        self.assertEqual(f.content_hash, HELLO_SHA256)
        self.assertEqual(run_catch_up("content_hash"), 0)

    def test_leaves_existing_hashes_and_folders_alone(self):
        f = tree.create_file(
            self.user, "new.txt", content=ContentFile(b"x", name="new.txt")
        )
        File.objects.filter(pk=f.pk).update(content_hash="f" * 64)
        tree.create_folder(self.user, "Docs")

        self.assertEqual(run_catch_up("content_hash"), 0)
        f.refresh_from_db()
        self.assertEqual(f.content_hash, "f" * 64)

    def test_reanalyze_corrects_a_wrong_hash(self):
        f = tree.create_file(
            self.user, "new.txt", content=ContentFile(HELLO, name="new.txt")
        )
        File.objects.filter(pk=f.pk).update(content_hash="f" * 64)
        f.refresh_from_db()

        self.assertIn(
            f.pk, pending_hash_qs(reanalyze=True).values_list("pk", flat=True)
        )
        self.assertTrue(refresh_content_hash(f))
        f.refresh_from_db()
        self.assertEqual(f.content_hash, HELLO_SHA256)

    def test_does_not_overwrite_a_hash_written_meanwhile(self):
        f = self._legacy_file("old.txt", HELLO)

        def written_meanwhile(storage, name):
            # A concurrent content write lands while the blob is being read.
            File.objects.filter(pk=f.pk).update(content_hash=_sha256(b"fresh"))
            return HELLO_SHA256

        with patch(
            "workspace.files.services.content_hash.hash_storage_file",
            side_effect=written_meanwhile,
        ):
            self.assertFalse(refresh_content_hash(f))
        f.refresh_from_db()
        self.assertEqual(f.content_hash, _sha256(b"fresh"))

    def test_a_missing_blob_leaves_the_file_pending(self):
        f = self._legacy_file("gone.txt", HELLO)
        f.content.storage.delete(f.content.name)

        with self.assertLogs("workspace.files.services.content_hash", "WARNING"):
            self.assertFalse(refresh_content_hash(f))
        self.assertIn(f.pk, pending_hash_qs().values_list("pk", flat=True))
