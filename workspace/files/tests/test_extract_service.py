import io
import zipfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection
from django.db.models.signals import post_save
from django.test import TestCase, override_settings

from workspace.files.models import File
from workspace.files.services import tree
from workspace.files.services.extract import extract_zip
from workspace.files.services.names import ParentGone
from workspace.files.tests.blobs import written_blobs

User = get_user_model()


def _make_zip(entries):
    """Build an in-memory ZIP. ``entries`` is a list of (name, bytes_or_None) tuples;
    None means create a directory entry.

    Entries carry ZipInfo's fixed default timestamp rather than the current
    time, so the bytes - and what the type detection model makes of them -
    do not change from one run to the next.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            if data is None:
                zi = zipfile.ZipInfo(name if name.endswith("/") else name + "/")
                zf.writestr(zi, b"")
            else:
                zi = zipfile.ZipInfo(name)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, data)
    buf.seek(0)
    return buf.read()


def _make_symlink_zip(name, target):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zi = zipfile.ZipInfo(name)
        # Symlink bit in external_attr (high 16 bits = unix mode, 0o120000 = symlink)
        zi.external_attr = (0o120777 & 0xFFFF) << 16
        zf.writestr(zi, target)
    buf.seek(0)
    return buf.read()


class ExtractZipServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@example.com", password="pw"
        )
        self.dest = tree.create_folder(self.user, "dest")

    def _make_archive_file(
        self, payload, name="archive.zip", mime="application/zip", type_label=None
    ):
        f = tree.create_file(
            self.user,
            name,
            parent=None,
            content=ContentFile(payload, name=name),
            mime_type=mime,
        )
        if type_label is not None:
            f.type = type_label
            f.save(update_fields=["type"])
        return f

    def test_extract_creates_files_and_subfolders(self):
        payload = _make_zip(
            [
                ("hello.txt", b"hello world"),
                ("sub/", None),
                ("sub/nested.txt", b"nested content"),
            ]
        )
        archive = self._make_archive_file(payload)

        result = extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(result["destination_uuid"], str(self.dest.uuid))
        self.assertEqual(result["files_created"], 2)

        hello = File.objects.get(parent=self.dest, name="hello.txt")
        self.assertEqual(hello.content.read(), b"hello world")

        sub = File.objects.get(parent=self.dest, name="sub", node_type="folder")

        nested = File.objects.get(parent=sub, name="nested.txt")
        self.assertEqual(nested.content.read(), b"nested content")

    def test_extract_rejects_zip_slip(self):
        payload = _make_zip([("../evil.txt", b"bad")])
        archive = self._make_archive_file(payload)

        with self.assertRaises(ValueError) as ctx:
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("unsafe", str(ctx.exception).lower())
        self.assertEqual(File.objects.filter(parent=self.dest).count(), 0)

    def test_extract_rejects_absolute_path(self):
        payload = _make_zip([("/etc/passwd", b"bad")])
        archive = self._make_archive_file(payload)
        with self.assertRaises(ValueError):
            extract_zip(archive, self.dest, acting_user=self.user)

    def test_extract_rejects_windows_drive(self):
        payload = _make_zip([("C:/Windows/evil.dll", b"bad")])
        archive = self._make_archive_file(payload)
        with self.assertRaises(ValueError):
            extract_zip(archive, self.dest, acting_user=self.user)

    def test_extract_ignores_symlinks(self):
        payload = _make_symlink_zip("link", "/etc/passwd")
        archive = self._make_archive_file(payload)

        result = extract_zip(archive, self.dest, acting_user=self.user)
        self.assertEqual(result["files_created"], 0)
        self.assertFalse(File.objects.filter(parent=self.dest, name="link").exists())

    @override_settings(FILES_EXTRACT_MAX_BYTES=10)
    def test_extract_size_limit(self):
        payload = _make_zip([("big.txt", b"X" * 1000)])
        archive = self._make_archive_file(payload)
        with self.assertRaises(ValueError) as ctx:
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("too large", str(ctx.exception).lower())

    @override_settings(FILES_EXTRACT_MAX_ENTRIES=2)
    def test_extract_entry_limit(self):
        payload = _make_zip(
            [
                ("a.txt", b"a"),
                ("b.txt", b"b"),
                ("c.txt", b"c"),
            ]
        )
        archive = self._make_archive_file(payload)
        with self.assertRaises(ValueError) as ctx:
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("too many", str(ctx.exception).lower())

    def test_extract_rejects_non_zip_mime(self):
        archive = self._make_archive_file(
            b"not a zip", mime="text/plain", name="note.txt"
        )
        with self.assertRaises(ValueError) as ctx:
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("zip", str(ctx.exception).lower())

    def test_extract_rejects_corrupted_archive(self):
        archive = self._make_archive_file(
            b"PK\x03\x04 garbage", mime="application/zip", type_label="zip"
        )
        with self.assertRaises(ValueError) as ctx:
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("corrupt", str(ctx.exception).lower())

    def test_extract_is_atomic_on_failure(self):
        payload = _make_zip(
            [
                ("ok.txt", b"ok"),
                ("../evil.txt", b"bad"),
            ]
        )
        archive = self._make_archive_file(payload)
        with self.assertRaises(ValueError):
            extract_zip(archive, self.dest, acting_user=self.user)
        self.assertEqual(File.objects.filter(parent=self.dest).count(), 0)

    @override_settings(FILES_EXTRACT_MAX_BYTES=1024)
    def test_extract_size_limit_enforced_on_actual_bytes_not_header(self):
        """A malicious ZIP can under-report ``file_size`` in the central directory
        to bypass a header-based pre-check, then decompress to a much larger blob.
        Defence: the cap must be enforced on the *streamed decompressed bytes*,
        not on the untrusted header. We simulate the bypass by making the entry
        claim ``file_size = 1`` while the underlying decompressor streams 3 KiB.
        With the cap at 1 KiB, the extractor must raise ``Archive too large``."""
        payload = _make_zip([("big.txt", b"X" * 3000)])
        archive = self._make_archive_file(payload)

        # Stream that yields way more bytes than the header claims.
        class FakeStream(io.RawIOBase):
            def __init__(self):
                self._chunks = [b"X" * 1024, b"Y" * 1024, b"Z" * 1024]

            def read(self, n=-1):
                return self._chunks.pop(0) if self._chunks else b""

            def readable(self):
                return True

        orig_open = zipfile.ZipFile.open

        def lying_open(self, name_or_info, *args, **kwargs):
            # Honour the original `open` for everything except our target.
            target = (
                name_or_info.filename
                if hasattr(name_or_info, "filename")
                else name_or_info
            )
            if target == "big.txt":
                return FakeStream()
            return orig_open(self, name_or_info, *args, **kwargs)

        orig_infolist = zipfile.ZipFile.infolist

        def lying_infolist(self):
            entries = orig_infolist(self)
            for e in entries:
                # Under-report file_size in the header so a naive pre-check passes.
                e.file_size = 1
            return entries

        with (
            patch.object(zipfile.ZipFile, "open", lying_open),
            patch.object(zipfile.ZipFile, "infolist", lying_infolist),
        ):
            with self.assertRaises(ValueError) as ctx:
                extract_zip(archive, self.dest, acting_user=self.user)
        self.assertIn("too large", str(ctx.exception).lower())

    def test_extract_to_root_when_dest_is_none(self):
        payload = _make_zip(
            [
                ("hello.txt", b"hi"),
                ("sub/nested.txt", b"nested"),
            ]
        )
        archive = self._make_archive_file(payload)

        result = extract_zip(archive, None, acting_user=self.user)

        self.assertIsNone(result["destination_uuid"])
        self.assertEqual(result["files_created"], 2)

        hello = File.objects.get(
            owner=self.user,
            parent=None,
            name="hello.txt",
            node_type="file",
        )
        self.assertEqual(hello.content.read(), b"hi")

        sub = File.objects.get(
            owner=self.user,
            parent=None,
            name="sub",
            node_type="folder",
        )
        nested = File.objects.get(parent=sub, name="nested.txt")
        self.assertEqual(nested.content.read(), b"nested")

    def test_extract_accepts_x_zip_compressed_mime(self):
        payload = _make_zip([("hello.txt", b"hi")])
        archive = self._make_archive_file(payload, mime="application/x-zip-compressed")

        result = extract_zip(archive, self.dest, acting_user=self.user)

        self.assertGreater(result["files_created"], 0)
        self.assertTrue(
            File.objects.filter(parent=self.dest, name="hello.txt").exists()
        )

    def test_extract_cleans_up_blobs_on_rollback(self):
        """When extraction fails partway through, blobs already written to
        storage before the failure must be deleted (no orphans)."""
        payload = _make_zip(
            [
                ("ok.txt", b"first entry, will succeed"),
                ("../evil.txt", b"second entry, triggers zip-slip rejection"),
            ]
        )
        archive = self._make_archive_file(payload)

        with written_blobs() as blobs:
            with self.assertRaises(ValueError):
                extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(File.objects.filter(parent=self.dest).count(), 0)
        self.assertEqual(len(blobs), 1)
        self.assertFalse(default_storage.exists(blobs[0]))

    def test_extract_streams_entries_via_tempfile_not_contentfile(self):
        """Regression test: large entries must flow through a temp file, not be
        buffered fully in RAM via ContentFile. Mirrors the outbound streaming
        pattern in ``ContentMixin._build_zip_stream`` (constant-RAM downloads)."""
        from workspace.files.services import extract as extract_mod

        payload = _make_zip([("hello.txt", b"hello world")])
        archive = self._make_archive_file(payload)

        with patch.object(
            extract_mod,
            "TemporaryUploadedFile",
            wraps=extract_mod.TemporaryUploadedFile,
        ) as spy:
            result = extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(result["files_created"], 1)
        self.assertGreaterEqual(
            spy.call_count,
            1,
            "TemporaryUploadedFile must be instantiated for each extracted entry "
            "to keep RAM bounded (see ContentMixin._build_zip_stream for the "
            "outbound streaming pattern this mirrors).",
        )

    def test_extract_stores_real_file_sizes(self):
        """Regression test: extracted entries must persist their real byte
        count. ``UploadedFile.size`` is a plain attribute set in ``__init__``
        (not recomputed after writes), so streaming chunks into a
        ``TemporaryUploadedFile(size=0)`` left every extracted file recorded
        as 0 bytes in the DB while the blob on storage was fine."""
        payload = _make_zip(
            [
                ("hello.txt", b"hello world"),
                ("sub/", None),
                ("sub/nested.txt", b"nested content"),
            ]
        )
        archive = self._make_archive_file(payload)

        extract_zip(archive, self.dest, acting_user=self.user)

        hello = File.objects.get(parent=self.dest, name="hello.txt")
        self.assertEqual(hello.size, len(b"hello world"))
        sub = File.objects.get(parent=self.dest, name="sub", node_type="folder")
        nested = File.objects.get(parent=sub, name="nested.txt")
        self.assertEqual(nested.size, len(b"nested content"))

    def test_no_transaction_is_held_while_an_entry_decompresses(self):
        from workspace.files.services import extract as extract_mod

        payload = _make_zip([("a.txt", b"a"), ("sub/b.txt", b"b")])
        archive = self._make_archive_file(payload)
        depth_outside = len(connection.atomic_blocks)
        depths = []
        real = extract_mod._stream_entry_to_tempfile

        def recording(*args, **kwargs):
            depths.append(len(connection.atomic_blocks))
            return real(*args, **kwargs)

        with patch.object(extract_mod, "_stream_entry_to_tempfile", recording):
            extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(depths, [depth_outside, depth_outside])

    def test_no_transaction_is_held_while_an_entry_is_hashed_and_stored(self):
        """A large entry takes long to hash and to store, on a bucket most of
        all: neither may hold SQLite's writer."""
        archive = self._make_archive_file(_make_zip([("a.txt", b"a")]))
        depth_outside = len(connection.atomic_blocks)
        storage = File._meta.get_field("content").storage
        depths = {}

        def recording(step, real):
            def run(*args, **kwargs):
                depths[step] = len(connection.atomic_blocks)
                return real(*args, **kwargs)

            return run

        with (
            patch.object(tree, "upload_hash", recording("hash", tree.upload_hash)),
            patch.object(storage, "save", recording("store", storage.save)),
        ):
            extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(depths, {"hash": depth_outside, "store": depth_outside})

    def test_a_checkpoint_is_told_how_much_of_the_archive_is_behind(self):
        archive = self._make_archive_file(
            _make_zip([("a.txt", b"a"), ("sub/", None), ("b.txt", b"b")])
        )
        told = []

        extract_zip(archive, self.dest, acting_user=self.user, checkpoint=told.append)

        with zipfile.ZipFile(archive.content.open("rb")) as zf:
            first, folder, _last = (info.compress_size for info in zf.infolist())
        self.assertEqual(told, [0, first, first + folder])

    def test_a_checkpoint_that_raises_leaves_nothing_behind(self):
        class Stop(Exception):
            pass

        archive = self._make_archive_file(
            _make_zip([("new/a.txt", b"a"), ("new/b.txt", b"b")])
        )

        def stop_after_the_first(bytes_read):
            if bytes_read:
                self.assertTrue(File.objects.filter(name="a.txt").exists())
                raise Stop

        with self.assertRaises(Stop):
            extract_zip(
                archive,
                self.dest,
                acting_user=self.user,
                checkpoint=stop_after_the_first,
            )

        self.assertFalse(File.objects.filter(parent=self.dest).exists())
        self.assertFalse(File.objects.filter(name__in=["a.txt", "b.txt"]).exists())

    def test_a_failure_takes_back_what_was_created_and_nothing_else(self):
        existing = tree.create_folder(self.user, "sub", self.dest)
        kept = tree.create_file(
            self.user, "kept.txt", existing, content=ContentFile(b"k", name="k")
        )
        payload = _make_zip(
            [
                ("sub/a.txt", b"a"),
                ("new/deep/b.txt", b"b"),
                ("../evil.txt", b"bad"),
            ]
        )
        archive = self._make_archive_file(payload)

        with self.assertRaises(ValueError):
            extract_zip(archive, self.dest, acting_user=self.user)

        self.assertEqual(
            set(File.objects.filter(owner=self.user).values_list("name", flat=True)),
            {"dest", "sub", "kept.txt", "archive.zip"},
        )
        self.assertTrue(default_storage.exists(kept.content.name))
        self.assertFalse(default_storage.exists("files/users/alice/dest/sub/a.txt"))
        self.assertFalse(default_storage.exists("files/users/alice/dest/new"))

    def test_a_failure_spares_what_someone_else_put_in_a_created_folder(self):
        payload = _make_zip(
            [
                ("new/deep/a.txt", b"a"),
                ("new/b.txt", b"b"),
                ("../evil.txt", b"bad"),
            ]
        )
        archive = self._make_archive_file(payload)
        added = {}

        # Someone drops a file in "new" while the archive is still extracting.
        def add_beside(sender, instance, created, **kwargs):
            if created and instance.name == "a.txt" and not added:
                new_folder = File.objects.get(name="new", parent=self.dest)
                added["file"] = tree.create_file(
                    self.user,
                    "theirs.txt",
                    new_folder,
                    content=ContentFile(b"theirs", name="theirs.txt"),
                )

        post_save.connect(add_beside, sender=File, weak=False)
        try:
            with self.assertRaises(ValueError):
                extract_zip(archive, self.dest, acting_user=self.user)
        finally:
            post_save.disconnect(add_beside, sender=File)

        theirs = added["file"]
        self.assertTrue(File.objects.filter(pk=theirs.pk).exists())
        self.assertTrue(default_storage.exists(theirs.content.name))
        self.assertEqual(
            set(
                File.objects.filter(parent=theirs.parent).values_list("name", flat=True)
            ),
            {"theirs.txt"},
        )
        self.assertFalse(
            File.objects.filter(name__in=["a.txt", "b.txt", "deep"]).exists()
        )

    def test_a_folder_trashed_between_two_entries_receives_no_more(self):
        from workspace.files.services import trash

        for following in ("new/b.txt", "new/deep/b.txt"):
            with self.subTest(following=following):
                self._assert_refused_once_trashed(trash, following)

    def _assert_refused_once_trashed(self, trash, following):
        payload = _make_zip([("new/a.txt", b"a"), (following, b"b")])
        archive = self._make_archive_file(payload, name=f"{len(following)}.zip")

        # Someone trashes the folder once the first entry is in it.
        def trash_after_first(sender, instance, created, **kwargs):
            if created and instance.name == "a.txt":
                trash.soft_delete(instance.parent, acting_user=self.user)

        post_save.connect(trash_after_first, sender=File, weak=False)
        try:
            with self.assertRaises(ParentGone):
                extract_zip(archive, self.dest, acting_user=self.user)
        finally:
            post_save.disconnect(trash_after_first, sender=File)

        self.assertFalse(
            File.objects.filter(name__in=["a.txt", "b.txt", "deep", "new"]).exists()
        )

    def test_extract_reuses_existing_intermediate_folder(self):
        payload = _make_zip(
            [
                ("sub/a.txt", b"a"),
                ("sub/b.txt", b"b"),
            ]
        )
        archive = self._make_archive_file(payload)
        extract_zip(archive, self.dest, acting_user=self.user)
        subs = File.objects.filter(parent=self.dest, name="sub", node_type="folder")
        self.assertEqual(subs.count(), 1)
        self.assertEqual(File.objects.filter(parent=subs.first()).count(), 2)


class ExtractToRootScopeTests(TestCase):
    """At the root, an archive's folders only merge into the extractor's own."""

    def setUp(self):
        from django.contrib.auth.models import Group

        self.alice = User.objects.create_user(username="alice", password="pw")
        self.bob = User.objects.create_user(username="bob", password="pw")
        self.other = Group.objects.create(name="Other")
        self.bob.groups.add(self.other)
        self.bob_docs = tree.create_folder(self.bob, "Docs")
        self.group_root = tree.create_folder(self.bob, "OtherRoot", group=self.other)

    def _archive(self, entries):
        archive = tree.create_file(
            self.alice,
            "a.zip",
            content=ContentFile(_make_zip(entries), name="a.zip"),
            mime_type="application/zip",
        )
        archive.type = "zip"
        archive.save(update_fields=["type"])
        return archive

    def test_entries_never_land_in_another_users_or_groups_root_folder(self):
        archive = self._archive(
            [("Docs/planted.txt", b"hi"), ("OtherRoot/Inbox/evil.txt", b"evil")]
        )

        extract_zip(archive, None, acting_user=self.alice)

        planted = File.objects.get(name="planted.txt")
        evil = File.objects.get(name="evil.txt")
        self.assertNotEqual(planted.parent_id, self.bob_docs.pk)
        self.assertEqual(planted.parent.owner, self.alice)
        self.assertIsNone(planted.group_id)
        self.assertIsNone(evil.group_id)
        self.assertEqual(evil.parent.parent.owner, self.alice)
        self.assertFalse(File.objects.filter(parent=self.group_root).exists())
        self.assertFalse(File.objects.filter(parent=self.bob_docs).exists())

    def test_entries_merge_into_the_extractors_own_root_folder(self):
        own = tree.create_folder(self.alice, "Docs")
        archive = self._archive([("docs/mine.txt", b"mine")])

        extract_zip(archive, None, acting_user=self.alice)

        self.assertEqual(File.objects.get(name="mine.txt").parent_id, own.pk)
