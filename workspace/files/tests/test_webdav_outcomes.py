"""What a WebDAV request leaves behind it.

One that is refused, or that fails halfway, leaves the tree as it found it.
One that succeeds leaves what it was asked for: a MOVE or a COPY over something
in place, a COPY without the members, a lock gone with the file it was on.
"""

import unicodedata
from datetime import timedelta
from unittest import mock
from urllib.parse import quote

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import DatabaseError
from django.test import override_settings
from django.utils import timezone

from workspace.common.tests.media import IsolatedMediaRootMixin
from workspace.core.tests.subscribers import held_subscribers
from workspace.files.models import (
    File,
    FileFavorite,
    FileScan,
    FileShare,
    UserStorageQuota,
)
from workspace.files.services import tree
from workspace.files.tests.stream import told
from workspace.files.tests.test_webdav import DAV, DAV_HOME, HOME
from workspace.files.tests.test_webdav_namespace import (
    _LOCK_BODY,
    _DavTestCase,
    _wsgi,
)
from workspace.files.webdav.namespace import GROUPS, SHARED

BLOCKING = {
    "FILES_MALWARE_SCAN_ENABLED": True,
    "FILES_MALWARE_ON_DETECTION": "block",
}


class _OutcomeTestCase(IsolatedMediaRootMixin, _DavTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _live(self, owner=None):
        """``{path: bytes}`` of the live nodes of *owner*, None for a folder
        and for a file never written."""
        nodes = File.objects.filter(
            owner=owner or self.user, group__isnull=True, deleted_at__isnull=True
        )
        return {
            node.path: self._body(node) if node.is_file() and node.content else None
            for node in nodes
        }

    def _transfer(self, verb, source, destination, **headers):
        """*verb* from *source* to *destination*, both paths of the mount."""
        code, _, body = self._request(
            verb,
            _wsgi(source),
            headers={"Destination": DAV + quote(destination), **headers},
        )
        return code, body

    def _lock(self, path, depth="0", **headers):
        code, answered, _ = self._request(
            "LOCK",
            _wsgi(path),
            body=_LOCK_BODY,
            headers={"Content-Type": "application/xml", "Depth": depth, **headers},
        )
        self.assertIn(code, (200, 201))
        return answered["Lock-Token"].strip("<>")

    def _locked_by_bob(self, node):
        now = timezone.now()
        File.objects.filter(pk=node.pk).update(
            locked_by=self.other,
            locked_at=now,
            lock_expires_at=now + timedelta(minutes=5),
        )

    def _quarantined(self, node):
        FileScan.objects.create(
            file=node,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at=timezone.now(),
        )
        return node


class PutTests(_OutcomeTestCase):
    def _never_written(self, **lock):
        """The empty file bob's LOCK of a new name leaves, shared with alice."""
        node = tree.create_file(self.other, "draft.txt")
        File.objects.filter(pk=node.pk).update(**lock)
        return node

    def test_a_put_refused_by_the_share_leaves_a_never_written_file(self):
        node = self._never_written()
        share = self._share(node, FileShare.Permission.READ_ONLY)

        code, _, _ = self._request("PUT", f"/{SHARED}/draft.txt", body=b"mine now")

        self.assertEqual(code, 403)
        self.assertTrue(File.objects.filter(pk=node.pk).exists())
        self.assertTrue(FileShare.objects.filter(pk=share.pk).exists())

    def test_a_put_refused_by_a_lock_leaves_a_never_written_file(self):
        node = self._never_written(
            locked_by=self.other,
            locked_at=timezone.now(),
            lock_expires_at=timezone.now() + timedelta(minutes=5),
        )
        self._share(node, FileShare.Permission.READ_WRITE)

        code, _, _ = self._request("PUT", f"/{SHARED}/draft.txt", body=b"mine now")

        self.assertEqual(code, 423)
        self.assertTrue(File.objects.filter(pk=node.pk).exists())

    def test_a_put_that_fails_leaves_the_empty_file_that_was_there(self):
        node = tree.create_file(self.user, "draft.txt")

        code, _, _ = self._request(
            "PUT", f"{HOME}/draft.txt", body=b"cut", content_length="100"
        )

        self.assertEqual(code, 400)
        self.assertTrue(File.objects.filter(pk=node.pk).exists())

    def test_a_failed_upload_of_a_new_file_takes_back_its_announcement(self):
        with held_subscribers():
            with self.captureOnCommitCallbacks(execute=True):
                resource = self._resolve(HOME).create_empty_resource("new.txt")
            resource.begin_write().write(b"cut")
            with self.captureOnCommitCallbacks(execute=True):
                resource.end_write(with_errors=True)

        self.assertEqual(self._live(), {})
        events = [
            (kind, data["uuid"])
            for kind, data in told(self.user)
            if kind.startswith("files.file.")
        ]
        self.assertEqual(
            [kind for kind, _ in events], ["files.file.created", "files.file.deleted"]
        )
        self.assertEqual(events[0][1], events[1][1])

    def test_an_upload_whose_last_write_fails_leaves_no_empty_file(self):
        for target, error in (
            ("replace_content_storage", DatabaseError("gone")),
            ("_StreamingWriteBuffer.finalize", OSError("No space left on device")),
        ):
            with (
                self.subTest(failing=target),
                mock.patch(
                    f"workspace.files.webdav.resources.{target}", side_effect=error
                ),
            ):
                code, _, _ = self._request("PUT", f"{HOME}/new.txt", body=b"small")

                self.assertEqual(code, 500)
                self.assertEqual(self._live(), {})

    def test_a_put_refused_by_a_lock_left_on_its_name_creates_nothing(self):
        """The file can leave without its DAV lock: trashed in the app."""
        node = self._file(self.user, "a.txt", b"v1")
        self._lock(f"{HOME}/a.txt")
        File.objects.filter(pk=node.pk).update(deleted_at=timezone.now())

        code, _, _ = self._request("PUT", f"{HOME}/a.txt", body=b"v2")

        self.assertEqual(code, 423)
        self.assertEqual(self._live(), {})


class LockLeavesWithTheFileTests(_OutcomeTestCase):
    def _assert_free(self, node, path):
        node.refresh_from_db()
        self.assertIsNone(node.locked_by)
        self.assertEqual(node.lock_token, "")
        code, _, _ = self._request("PUT", path, body=b"again")
        self.assertEqual(code, 201)

    def test_a_deleted_file(self):
        node = self._file(self.user, "a.txt", b"v1")
        token = self._lock(f"{HOME}/a.txt")

        code, _, _ = self._request(
            "DELETE", f"{HOME}/a.txt", headers={"If": f"(<{token}>)"}
        )

        self.assertEqual(code, 204)
        self._assert_free(node, f"{HOME}/a.txt")

    def test_a_moved_file(self):
        node = self._file(self.user, "a.txt", b"v1")
        token = self._lock(f"{HOME}/a.txt")

        code, _ = self._transfer(
            "MOVE", f"{HOME}/a.txt", f"{HOME}/b.txt", If=f"(<{token}>)"
        )

        self.assertEqual(code, 201)
        self._assert_free(node, f"{HOME}/a.txt")

    def test_a_deleted_or_moved_folder(self):
        for verb in ("DELETE", "MOVE"):
            with self.subTest(verb=verb):
                tree.create_folder(self.user, "Docs")
                token = self._lock(f"{HOME}/Docs", depth="infinity")
                headers = {"If": f"(<{token}>)"}
                if verb == "MOVE":
                    headers["Destination"] = f"{DAV_HOME}/Moved"
                code, _, _ = self._request(verb, f"{HOME}/Docs", headers=headers)
                self.assertIn(code, (201, 204))

                code, _, _ = self._request("MKCOL", f"{HOME}/Docs")
                self.assertEqual(code, 201)
                code, _, _ = self._request("PUT", f"{HOME}/Docs/new.txt", body=b"x")
                self.assertEqual(code, 201)
                File.objects.filter(owner=self.user).delete()

    def test_a_file_saved_over_keeps_its_own(self):
        """An editor that holds the document saves by renaming over it."""
        node = self._file(self.user, "a.txt", b"v1")
        self._file(self.user, "a.tmp", b"v2")
        token = self._lock(f"{HOME}/a.txt")

        code, _ = self._transfer(
            "MOVE",
            f"{HOME}/a.tmp",
            f"{HOME}/a.txt",
            If=f"<{DAV_HOME}/a.txt> (<{token}>)",
        )

        self.assertEqual(code, 204)
        node.refresh_from_db()
        self.assertEqual(node.locked_by, self.user)
        code, _, _ = self._request("PUT", f"{HOME}/a.txt", body=b"no token")
        self.assertEqual(code, 423)

    def test_a_lock_without_a_timeout_lasts_three_minutes(self):
        node = self._file(self.user, "a.txt", b"v1")
        before = timezone.now()

        self._lock(f"{HOME}/a.txt")

        node.refresh_from_db()
        lasts = (node.lock_expires_at - before).total_seconds()
        self.assertAlmostEqual(lasts, 180, delta=10)


class MoveTests(_OutcomeTestCase):
    ACCENTED = "caf\u00e9"

    def test_between_the_two_unicode_forms_of_a_file_name(self):
        name = f"{self.ACCENTED}.txt"
        decomposed = unicodedata.normalize("NFD", name)
        for stored in ("composed", "decomposed"):
            for source, destination in ((name, decomposed), (decomposed, name)):
                with self.subTest(stored=stored, source=ascii(source)):
                    node = self._file(self.user, name, b"menu")
                    if stored == "decomposed":
                        self._stored_decomposed(node)

                    code, _ = self._transfer(
                        "MOVE", f"{HOME}/{source}", f"{HOME}/{destination}"
                    )

                    self.assertEqual(code, 204)
                    node.refresh_from_db()
                    self.assertIsNone(node.deleted_at)
                    self.assertEqual(node.name, name)
                    self.assertEqual(self._body(node), b"menu")
                    node.delete()

    def test_between_the_two_unicode_forms_of_a_folder_name(self):
        folder = tree.create_folder(self.user, self.ACCENTED)
        self._file(self.user, "a.txt", b"a", parent=folder)

        code, _ = self._transfer(
            "MOVE",
            f"{HOME}/{unicodedata.normalize('NFD', self.ACCENTED)}",
            f"{HOME}/{self.ACCENTED}",
        )

        self.assertEqual(code, 204)
        self.assertEqual(
            self._live(), {self.ACCENTED: None, f"{self.ACCENTED}/a.txt": b"a"}
        )

    def _docs(self):
        docs = tree.create_folder(self.user, "Docs")
        self._file(self.user, "a.txt", b"a", parent=docs)
        return docs

    MOVED = {"Moved": None, "Moved/a.txt": b"a"}

    def test_a_folder_locked_alone_moves_whole_with_its_token(self):
        self._docs()
        token = self._lock(f"{HOME}/Docs")

        code, _ = self._transfer(
            "MOVE", f"{HOME}/Docs", f"{HOME}/Moved", If=f"(<{token}>)"
        )

        self.assertEqual(code, 201)
        self.assertEqual(self._live(), self.MOVED)

    def test_a_folder_moves_whole_whatever_the_dates_inside(self):
        docs = self._docs()
        File.objects.filter(pk=docs.pk).update(
            updated_at=timezone.now() - timedelta(days=30)
        )
        since = timezone.now() - timedelta(days=15)

        code, _ = self._transfer(
            "MOVE",
            f"{HOME}/Docs",
            f"{HOME}/Moved",
            **{"If-Unmodified-Since": since.strftime("%a, %d %b %Y %H:%M:%S GMT")},
        )

        self.assertEqual(code, 201)
        self.assertEqual(self._live(), self.MOVED)

    def test_a_folder_over_a_folder_takes_its_place(self):
        self._docs()
        old = tree.create_folder(self.user, "Moved")
        self._file(self.user, "old.txt", b"old", parent=old)

        code, _ = self._transfer("MOVE", f"{HOME}/Docs", f"{HOME}/Moved")

        self.assertEqual(code, 204)
        self.assertEqual(self._live(), self.MOVED)
        old.refresh_from_db()
        self.assertIsNotNone(old.deleted_at)

    def test_a_refused_move_leaves_what_it_would_have_replaced(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = tree.create_folder(self.user, "Team", group=team)
        docs = self._docs()
        inside = tree.create_folder(self.user, "Inside", parent=docs)
        self._file(self.user, "deep.txt", b"deep", parent=inside)
        held = self._file(self.user, "held.txt", b"held")
        self._locked_by_bob(held)
        tree.create_folder(self.user, "Kept")
        empty = tree.create_file(self.user, "empty.txt")
        self._locked_by_bob(empty)
        before = self._live()
        for source, destination, expected in (
            # Out of the group's root folder, over a folder.
            (f"/{GROUPS}/Team", f"{HOME}/Kept", 403),
            # A source somebody else holds.
            (f"{HOME}/held.txt", f"{HOME}/Kept", 423),
            (f"{HOME}/empty.txt", f"{HOME}/Docs/a.txt", 423),
            # A folder over the one that holds it.
            (f"{HOME}/Docs/Inside", f"{HOME}/Docs", 403),
            (f"{HOME}/Docs/a.txt", f"{HOME}/Docs", 403),
            # A target somebody else holds.
            (f"{HOME}/Docs", f"{HOME}/held.txt", 423),
        ):
            with self.subTest(source=source, destination=destination):
                code, _ = self._transfer("MOVE", source, destination)

                self.assertEqual(code, expected)
                self.assertEqual(self._live(), before)
        root.refresh_from_db()
        self.assertIsNone(root.deleted_at)

    def test_a_move_over_quota_leaves_what_it_would_have_replaced(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = tree.create_folder(self.user, "Team", group=team)
        big = tree.create_folder(self.user, "Big", parent=root)
        self._file(self.user, "a.bin", b"x" * 100, parent=big)
        kept = tree.create_folder(self.user, "Kept")
        self._file(self.user, "k.txt", b"k", parent=kept)
        UserStorageQuota.objects.create(user=self.user, quota_bytes=50)

        code, _ = self._transfer("MOVE", f"/{GROUPS}/Team/Big", f"{HOME}/Kept")

        self.assertEqual(code, 507)
        self.assertEqual(self._live(), {"Kept": None, "Kept/k.txt": b"k"})
        big.refresh_from_db()
        self.assertEqual(big.parent, root)

    def test_an_empty_file_over_a_file_takes_its_place(self):
        tree.create_file(self.user, "empty.txt")
        self._file(self.user, "full.txt", b"full")

        code, _ = self._transfer("MOVE", f"{HOME}/empty.txt", f"{HOME}/full.txt")

        self.assertEqual(code, 204)
        self.assertEqual(self._live(), {"full.txt": None})


class CopyTests(_OutcomeTestCase):
    def setUp(self):
        super().setUp()
        self.src = tree.create_folder(self.user, "src")
        self._file(self.user, "a.txt", b"v2", parent=self.src)

    def _dst(self):
        dst = tree.create_folder(self.user, "dst")
        self._file(self.user, "a.txt", b"v1", parent=dst)
        self._file(self.user, "old.txt", b"old", parent=dst)
        return dst

    SOURCE = {"src": None, "src/a.txt": b"v2"}
    BEFORE = {**SOURCE, "dst": None, "dst/a.txt": b"v1", "dst/old.txt": b"old"}

    def test_a_folder_over_a_folder_replaces_its_members(self):
        dst = self._dst()
        deep = tree.create_folder(self.user, "deep", parent=self.src)
        self._file(self.user, "b.txt", b"b", parent=deep)
        FileFavorite.objects.create(owner=self.user, file=dst)

        code, _ = self._transfer("COPY", f"{HOME}/src", f"{HOME}/dst")

        self.assertEqual(code, 204)
        inside = {"a.txt": b"v2", "deep": None, "deep/b.txt": b"b"}
        self.assertEqual(
            self._live(),
            {"src": None, "dst": None}
            | {f"src/{path}": body for path, body in inside.items()}
            | {f"dst/{path}": body for path, body in inside.items()},
        )
        # The folder in place is the same one: what hangs off it survives.
        dst.refresh_from_db()
        self.assertIsNone(dst.deleted_at)
        self.assertTrue(FileFavorite.objects.filter(file=dst).exists())
        # What it held can be restored.
        self.assertEqual(
            set(
                File.objects.filter(deleted_at__isnull=False).values_list(
                    "name", flat=True
                )
            ),
            {"a.txt", "old.txt"},
        )

    def test_a_folder_over_the_root_of_a_group_replaces_its_members(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = tree.create_folder(self.user, "Team", group=team)
        self._file(self.user, "old.txt", b"old", parent=root)

        code, _ = self._transfer("COPY", f"{HOME}/src", f"/{GROUPS}/Team")

        self.assertEqual(code, 204)
        root.refresh_from_db()
        self.assertIsNone(root.deleted_at)
        members = File.objects.filter(parent=root, deleted_at__isnull=True)
        self.assertEqual([self._body(node) for node in members], [b"v2"])
        self.assertEqual([node.group for node in members], [team])

    def test_a_folder_without_its_members(self):
        for depth_0_over in ("nothing", "a folder", "a file"):
            with self.subTest(over=depth_0_over):
                if depth_0_over == "a folder":
                    self._file(
                        self.user,
                        "old.txt",
                        b"old",
                        parent=tree.create_folder(self.user, "dst"),
                    )
                elif depth_0_over == "a file":
                    self._file(self.user, "dst", b"old")

                code, _ = self._transfer(
                    "COPY", f"{HOME}/src", f"{HOME}/dst", Depth="0"
                )

                self.assertEqual(code, 201 if depth_0_over == "nothing" else 204)
                self.assertEqual(self._live(), {**self.SOURCE, "dst": None})
                self.assertTrue(
                    File.objects.get(name="dst", deleted_at__isnull=True).is_folder()
                )
                File.objects.filter(name="dst").delete()

    def test_a_file_over_a_file_replaces_its_content_in_place(self):
        target = self._file(self.user, "b.txt", b"v1")
        FileFavorite.objects.create(owner=self.user, file=target)

        code, _ = self._transfer("COPY", f"{HOME}/src/a.txt", f"{HOME}/b.txt")

        self.assertEqual(code, 204)
        self.assertEqual(self._live(), {**self.SOURCE, "b.txt": b"v2"})
        self.assertEqual(self._body(target), b"v2")
        self.assertTrue(FileFavorite.objects.filter(file=target).exists())

    def test_across_kinds(self):
        self._file(self.user, "file", b"f")
        self._dst()

        code, _ = self._transfer("COPY", f"{HOME}/file", f"{HOME}/dst")
        self.assertEqual(code, 204)
        self.assertEqual(self._live(), {**self.SOURCE, "file": b"f", "dst": b"f"})

        code, _ = self._transfer("COPY", f"{HOME}/src", f"{HOME}/file")
        self.assertEqual(code, 204)
        self.assertEqual(
            self._live(),
            {**self.SOURCE, "dst": b"f", "file": None, "file/a.txt": b"v2"},
        )

    def test_an_empty_file_over_a_file_takes_its_place(self):
        tree.create_file(self.user, "empty.txt")
        self._file(self.user, "full.txt", b"full")

        code, _ = self._transfer("COPY", f"{HOME}/empty.txt", f"{HOME}/full.txt")

        self.assertEqual(code, 204)
        self.assertEqual(
            self._live(), {**self.SOURCE, "empty.txt": None, "full.txt": None}
        )

    def test_a_name_held_in_another_case_is_refused(self):
        self._dst()

        for source, depth in (("src", "infinity"), ("src", "0"), ("src/a.txt", "0")):
            with self.subTest(source=source, depth=depth):
                code, _ = self._transfer(
                    "COPY", f"{HOME}/{source}", f"{HOME}/DST", Depth=depth
                )

                self.assertEqual(code, 412)
                self.assertEqual(self._live(), self.BEFORE)

    def test_a_shared_file_never_goes_over_mine(self):
        self._share(self._file(self.other, "theirs.txt", b"theirs"))
        self._file(self.user, "mine.txt", b"mine")

        code, _ = self._transfer("COPY", f"/{SHARED}/theirs.txt", f"{HOME}/mine.txt")

        self.assertEqual(code, 403)
        self.assertEqual(self._live(), {**self.SOURCE, "mine.txt": b"mine"})

    def test_a_copy_over_a_shared_file_follows_the_share(self):
        theirs = self._file(self.other, "theirs.txt", b"theirs")
        share = self._share(theirs, FileShare.Permission.READ_ONLY)

        for source in ("src/a.txt", "src"):
            code, _ = self._transfer(
                "COPY", f"{HOME}/{source}", f"/{SHARED}/theirs.txt"
            )
            self.assertEqual(code, 403)
            self.assertEqual(self._live(self.other), {"theirs.txt": b"theirs"})
            self.assertEqual(self._live(), self.SOURCE)

        FileShare.objects.filter(pk=share.pk).update(
            permission=FileShare.Permission.READ_WRITE
        )
        code, _ = self._transfer("COPY", f"{HOME}/src/a.txt", f"/{SHARED}/theirs.txt")
        self.assertEqual(code, 204)
        self.assertEqual(self._live(self.other), {"theirs.txt": b"v2"})
        code, _ = self._transfer("COPY", f"{HOME}/src", f"/{SHARED}/theirs.txt")
        self.assertEqual(code, 403)
        self.assertEqual(self._live(self.other), {"theirs.txt": b"v2"})

    @override_settings(**BLOCKING)
    def test_a_quarantined_file_never_goes_over_another(self):
        self._quarantined(self._file(self.user, "bad.txt", b"bad"))
        self._file(self.user, "good.txt", b"good")
        self._dst()
        before = self._live()

        for destination in ("good.txt", "dst"):
            with self.subTest(destination=destination):
                code, _ = self._transfer(
                    "COPY", f"{HOME}/bad.txt", f"{HOME}/{destination}"
                )

                self.assertEqual(code, 403)
                self.assertEqual(self._live(), before)

    @override_settings(**BLOCKING)
    def test_a_folder_leaves_its_quarantined_files_behind_and_names_them(self):
        deep = tree.create_folder(self.user, "deep", parent=self.src)
        self._quarantined(self._file(self.user, "top_bad.txt", b"x", parent=self.src))
        self._quarantined(self._file(self.user, "deep_bad.txt", b"x", parent=deep))
        self._dst()

        for destination in ("new", "dst"):
            with self.subTest(destination=destination):
                code, body = self._transfer(
                    "COPY", f"{HOME}/src", f"{HOME}/{destination}"
                )

                self.assertEqual(code, 207)
                self.assertIn(quote("/dav/My Files/src/top_bad.txt").encode(), body)
                self.assertIn(
                    quote("/dav/My Files/src/deep/deep_bad.txt").encode(), body
                )
                self.assertEqual(body.count(b"403"), 2)
                live = self._live()
                self.assertEqual(
                    {path for path in live if path.startswith(f"{destination}/")},
                    {f"{destination}/a.txt", f"{destination}/deep"},
                )

    def test_a_copy_over_quota_leaves_what_it_would_have_replaced(self):
        self._dst()
        big = tree.create_folder(self.user, "big")
        self._file(self.user, "a.txt", b"x" * 60, parent=big)
        self._file(self.user, "b.txt", b"x" * 60, parent=big)
        UserStorageQuota.objects.create(user=self.user, quota_bytes=200)
        before = self._live()

        for source, destination in (
            ("big/a.txt", "dst/a.txt"),
            ("big", "dst"),
            ("big", "dst/a.txt"),
        ):
            with self.subTest(source=source, destination=destination):
                if source == "big/a.txt":
                    UserStorageQuota.objects.update(quota_bytes=130)
                else:
                    UserStorageQuota.objects.update(quota_bytes=200)
                code, _ = self._transfer(
                    "COPY", f"{HOME}/{source}", f"{HOME}/{destination}"
                )

                self.assertEqual(code, 507)
                self.assertEqual(self._live(), before)
        self.assertFalse(File.objects.filter(deleted_at__isnull=False).exists())

    def test_a_copy_over_what_someone_else_holds_changes_nothing(self):
        dst = self._dst()
        self._locked_by_bob(File.objects.get(parent=dst, name="old.txt"))

        for destination in ("dst", "dst/old.txt"):
            with self.subTest(destination=destination):
                code, _ = self._transfer("COPY", f"{HOME}/src", f"{HOME}/{destination}")

                self.assertEqual(code, 423)
                self.assertEqual(self._live(), self.BEFORE)

    def test_a_copy_that_fails_halfway_changes_nothing(self):
        self._dst()
        self._file(self.user, "b.txt", b"b", parent=self.src)
        before = self._live()
        copy = tree.copy
        copied = []

        def fail_the_second(node, *args, **kwargs):
            if copied:
                raise OSError("No space left on device")
            copied.append(node)
            return copy(node, *args, **kwargs)

        with mock.patch(
            "workspace.files.services.tree.copy", side_effect=fail_the_second
        ):
            code, _ = self._transfer("COPY", f"{HOME}/src", f"{HOME}/dst")

        self.assertEqual(code, 500)
        self.assertEqual(self._live(), before)

    def test_a_node_never_goes_over_itself_nor_over_what_holds_it(self):
        accented = tree.create_folder(self.user, "\u00e9t\u00e9")
        self._file(self.user, "in.txt", b"in", parent=accented)
        before = self._live()
        decomposed = unicodedata.normalize("NFD", "\u00e9t\u00e9")

        for source, destination in (
            ("src/a.txt", "src"),
            ("\u00e9t\u00e9", decomposed),
            (decomposed, "\u00e9t\u00e9/in.txt"),
            (f"{decomposed}/in.txt", "\u00e9t\u00e9/in.txt"),
        ):
            with self.subTest(source=ascii(source), destination=ascii(destination)):
                code, _ = self._transfer(
                    "COPY", f"{HOME}/{source}", f"{HOME}/{destination}"
                )

                self.assertEqual(code, 403)
                self.assertEqual(self._live(), before)
