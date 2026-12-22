"""Tests for the WebDAV integration (domain controller, provider, resources)."""

import base64
import errno
import io
import os
import posixpath
from datetime import timedelta
from unittest import mock
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.signals import request_finished
from django.db import DatabaseError, connection
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from knox.models import AuthToken
from wsgidav.dav_error import (
    HTTP_CONFLICT,
    HTTP_FORBIDDEN,
    HTTP_LOCKED,
    HTTP_PRECONDITION_FAILED,
    DAVError,
)

from workspace.common.dav.auth import clear_auth_cache
from workspace.common.password_attempts import FROM_ONE_NETWORK, WINDOW
from workspace.common.storage.facade import BlobStorage
from workspace.common.tests.media import IsolatedMediaRootMixin, local_storage_only
from workspace.common.tests.wsgi import served_in_test
from workspace.files.models import (
    File,
    FileFavorite,
    FileScan,
    FileShare,
    GroupStorageQuota,
    UserStorageQuota,
)
from workspace.files.services import quota, trash, tree
from workspace.files.services.content_writes import update_content
from workspace.files.tests.layouts import tree_layout_only
from workspace.files.webdav.dc import DjangoBasicDomainController
from workspace.files.webdav.namespace import GROUPS, PERSONAL, SHARED
from workspace.files.webdav.provider import WorkspaceDAVProvider
from workspace.files.webdav.resources import (
    FileResource,
    FolderResource,
    PersonalCollection,
    RootCollection,
    _dest_parent,
    _StreamingWriteBuffer,
)

User = get_user_model()

# The user's personal tree: as wsgidav hands a path over, and as a client
# writes it in a Destination header.
HOME = f"/{PERSONAL}"
DAV = "http://testserver/dav"
DAV_HOME = DAV + quote(HOME)

_LOCK_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<lockinfo xmlns="DAV:">'
    b"<lockscope><exclusive/></lockscope>"
    b"<locktype><write/></locktype>"
    b"<owner><href>test</href></owner>"
    b"</lockinfo>"
)


def _make_environ(user=None, **extra):
    """Build a minimal WSGI environ dict for resource/provider tests."""
    env = {
        "REQUEST_METHOD": "GET",
        "SCRIPT_NAME": "",
        "PATH_INFO": "/",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "HTTP_HOST": "testserver",
        "wsgi.input": io.BytesIO(b""),
        "wsgidav.provider": None,
    }
    if user is not None:
        env["workspace.user"] = user
    env.update(extra)
    return env


# ── Domain Controller ─────────────────────────────────────────────────


class DomainControllerTests(TestCase):
    """Tests for DjangoBasicDomainController."""

    def setUp(self):
        # The auth cache is module-global and keyed on credentials only:
        # without a reset, a user cached by one test leaks into the next.
        clear_auth_cache()
        self.user = User.objects.create_user(
            username="davdc", email="dc@test.com", password="secret123"
        )
        # DC requires a wsgidav_app + config; we pass minimal stubs.
        self.dc = DjangoBasicDomainController(None, {})

    def tearDown(self):
        clear_auth_cache()

    def test_get_domain_realm(self):
        self.assertEqual(self.dc.get_domain_realm("/", {}), "Workspace")

    def test_require_authentication(self):
        self.assertTrue(self.dc.require_authentication("Workspace", {}))

    def test_digest_auth_not_supported(self):
        self.assertFalse(self.dc.supports_http_digest_auth())

    def test_basic_auth_valid_credentials(self):
        environ = {}
        result = self.dc.basic_auth_user("Workspace", "davdc", "secret123", environ)
        self.assertTrue(result)
        self.assertEqual(environ["workspace.user"], self.user)

    def test_basic_auth_wrong_password(self):
        environ = {}
        result = self.dc.basic_auth_user("Workspace", "davdc", "wrong", environ)
        self.assertFalse(result)
        self.assertNotIn("workspace.user", environ)

    def test_basic_auth_unknown_user(self):
        environ = {}
        result = self.dc.basic_auth_user("Workspace", "nobody", "pass", environ)
        self.assertFalse(result)

    def test_basic_auth_inactive_user(self):
        self.user.is_active = False
        self.user.save()
        environ = {}
        result = self.dc.basic_auth_user("Workspace", "davdc", "secret123", environ)
        self.assertFalse(result)

    def test_basic_auth_api_token_as_password(self):
        _, token = AuthToken.objects.create(self.user)
        environ = {}
        self.assertTrue(self.dc.basic_auth_user("Workspace", "davdc", token, environ))
        self.assertEqual(environ["workspace.user"], self.user)

    def test_basic_auth_api_token_for_user_without_usable_password(self):
        # The OIDC scenario: no usable local password, a token is the only
        # credential such an account can present over Basic auth.
        sso_user = User.objects.create_user(username="ssodav", email="sso@test.com")
        self.assertFalse(sso_user.has_usable_password())
        _, token = AuthToken.objects.create(sso_user)
        environ = {}
        self.assertTrue(self.dc.basic_auth_user("Workspace", "ssodav", token, environ))
        self.assertEqual(environ["workspace.user"], sso_user)


# ── Provider ──────────────────────────────────────────────────────────


class ProviderTests(TestCase):
    """Tests for WorkspaceDAVProvider."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="davprov", email="prov@test.com", password="pass"
        )
        self.provider = WorkspaceDAVProvider()
        self.environ = _make_environ(user=self.user)

    def test_root_returns_root_collection(self):
        res = self.provider.get_resource_inst("/", self.environ)
        self.assertIsInstance(res, RootCollection)

    def test_nonexistent_path_returns_none(self):
        res = self.provider.get_resource_inst(f"{HOME}/no/such/path", self.environ)
        self.assertIsNone(res)

    def test_file_path_returns_file_resource(self):
        tree.create_file(self.user, "doc.txt", mime_type="text/plain")
        res = self.provider.get_resource_inst(f"{HOME}/doc.txt", self.environ)
        self.assertIsInstance(res, FileResource)

    def test_folder_path_returns_folder_resource(self):
        tree.create_folder(self.user, "Photos")
        res = self.provider.get_resource_inst(f"{HOME}/Photos", self.environ)
        self.assertIsInstance(res, FolderResource)

    def test_nested_path_resolved(self):
        folder = tree.create_folder(self.user, "A")
        tree.create_file(self.user, "b.txt", parent=folder, mime_type="text/plain")
        res = self.provider.get_resource_inst(f"{HOME}/A/b.txt", self.environ)
        self.assertIsInstance(res, FileResource)

    def test_soft_deleted_file_not_resolved(self):
        f = tree.create_file(self.user, "gone.txt", mime_type="text/plain")
        trash.trash_subtree(f)
        res = self.provider.get_resource_inst(f"{HOME}/gone.txt", self.environ)
        self.assertIsNone(res)

    def test_no_user_returns_none(self):
        env = _make_environ()  # no user
        res = self.provider.get_resource_inst("/", env)
        self.assertIsNone(res)

    def test_trailing_slash_stripped(self):
        tree.create_folder(self.user, "Stuff")
        res = self.provider.get_resource_inst(f"{HOME}/Stuff/", self.environ)
        self.assertIsInstance(res, FolderResource)

    def test_user_isolation(self):
        """Files from another user are not visible."""
        other = User.objects.create_user(
            username="other", email="o@test.com", password="p"
        )
        tree.create_file(other, "secret.txt", mime_type="text/plain")
        res = self.provider.get_resource_inst(f"{HOME}/secret.txt", self.environ)
        self.assertIsNone(res)


# ── PersonalCollection ────────────────────────────────────────────────


class PersonalCollectionTests(TestCase):
    """Tests for the root of the user's personal tree."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="davroot", email="root@test.com", password="pass"
        )
        self.environ = _make_environ(user=self.user)
        self.root = PersonalCollection(HOME, self.environ)

    def test_member_names_empty(self):
        self.assertEqual(self.root.get_member_names(), [])

    def test_member_names_lists_root_items(self):
        tree.create_folder(self.user, "A")
        tree.create_file(self.user, "b.txt", mime_type="text/plain")
        names = self.root.get_member_names()
        self.assertIn("A", names)
        self.assertIn("b.txt", names)
        self.assertEqual(len(names), 2)

    def test_member_names_excludes_deleted(self):
        f = tree.create_file(self.user, "gone.txt", mime_type="text/plain")
        trash.trash_subtree(f)
        self.assertEqual(self.root.get_member_names(), [])

    def test_a_file_shared_with_several_people_is_listed_once(self):
        shared = tree.create_file(self.user, "shared.txt")
        for name in ("bob", "carol"):
            recipient = User.objects.create_user(username=name, password="pass")
            FileShare.objects.create(
                file=shared, shared_by=self.user, shared_with=recipient
            )

        self.assertEqual(self.root.get_member_names(), ["shared.txt"])
        self.assertEqual(len(self.root.get_member_list()), 1)

    def test_member_names_excludes_nested(self):
        folder = tree.create_folder(self.user, "Dir")
        tree.create_file(self.user, "child.txt", parent=folder, mime_type="text/plain")
        names = self.root.get_member_names()
        self.assertEqual(names, ["Dir"])

    def test_get_member_folder(self):
        tree.create_folder(self.user, "Docs")
        member = self.root.get_member("Docs")
        self.assertIsInstance(member, FolderResource)

    def test_get_member_file(self):
        tree.create_file(self.user, "a.txt", mime_type="text/plain")
        member = self.root.get_member("a.txt")
        self.assertIsInstance(member, FileResource)

    def test_get_member_missing(self):
        self.assertIsNone(self.root.get_member("nope"))

    def test_create_empty_resource(self):
        res = self.root.create_empty_resource("new.txt")
        self.assertIsInstance(res, FileResource)
        self.assertTrue(File.objects.filter(owner=self.user, name="new.txt").exists())

    def test_create_empty_resource_reuses_existing(self):
        """Concurrent PUT retry must reuse the existing file, not create a duplicate."""
        existing = tree.create_file(self.user, "dup.txt", parent=None)
        res = self.root.create_empty_resource("dup.txt")
        self.assertIsInstance(res, FileResource)
        self.assertEqual(
            File.objects.filter(
                owner=self.user,
                name="dup.txt",
                deleted_at__isnull=True,
            ).count(),
            1,
        )
        self.assertEqual(res._file.pk, existing.pk)

    def test_create_collection(self):
        self.root.create_collection("NewDir")
        self.assertTrue(
            File.objects.filter(
                owner=self.user, name="NewDir", node_type=File.NodeType.FOLDER
            ).exists()
        )


# ── FolderResource ────────────────────────────────────────────────────


class FolderResourceTests(TestCase):
    """Tests for FolderResource."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="davfold", email="fold@test.com", password="pass"
        )
        self.environ = _make_environ(user=self.user)
        self.folder = tree.create_folder(self.user, "Docs")
        self.res = FolderResource(f"{HOME}/Docs", self.environ, self.folder)

    def test_a_file_shared_with_several_people_is_listed_once(self):
        shared = tree.create_file(self.user, "shared.txt", parent=self.folder)
        for name in ("bob", "carol"):
            recipient = User.objects.create_user(username=name, password="pass")
            FileShare.objects.create(
                file=shared, shared_by=self.user, shared_with=recipient
            )

        self.assertEqual(self.res.get_member_names(), ["shared.txt"])

    def test_display_info(self):
        self.assertEqual(self.res.get_display_info(), {"type": "Directory"})

    def test_timestamps(self):
        self.assertEqual(
            self.res.get_creation_date(), self.folder.created_at.timestamp()
        )
        self.assertEqual(
            self.res.get_last_modified(), self.folder.updated_at.timestamp()
        )

    def test_member_names(self):
        tree.create_file(self.user, "a.txt", parent=self.folder, mime_type="text/plain")
        tree.create_folder(self.user, "Sub", parent=self.folder)
        names = self.res.get_member_names()
        self.assertCountEqual(names, ["a.txt", "Sub"])

    def test_member_names_excludes_deleted(self):
        f = tree.create_file(
            self.user, "del.txt", parent=self.folder, mime_type="text/plain"
        )
        trash.trash_subtree(f)
        self.assertEqual(self.res.get_member_names(), [])

    def test_get_member_returns_correct_type(self):
        tree.create_file(self.user, "f.txt", parent=self.folder, mime_type="text/plain")
        tree.create_folder(self.user, "D", parent=self.folder)
        self.assertIsInstance(self.res.get_member("f.txt"), FileResource)
        self.assertIsInstance(self.res.get_member("D"), FolderResource)
        self.assertIsNone(self.res.get_member("nope"))

    def test_create_empty_resource(self):
        res = self.res.create_empty_resource("new.txt")
        self.assertIsInstance(res, FileResource)
        self.assertTrue(
            File.objects.filter(
                owner=self.user, name="new.txt", parent=self.folder
            ).exists()
        )

    def test_create_empty_resource_reuses_existing(self):
        """Concurrent PUT retry must reuse the existing file in the folder."""
        existing = tree.create_file(self.user, "dup.txt", parent=self.folder)
        res = self.res.create_empty_resource("dup.txt")
        self.assertEqual(
            File.objects.filter(
                name="dup.txt",
                parent=self.folder,
                deleted_at__isnull=True,
            ).count(),
            1,
        )
        self.assertEqual(res._file.pk, existing.pk)

    def test_create_empty_resource_reuses_group_member_file(self):
        """In a group folder, reuse a file created by another group member."""
        group = Group.objects.create(name="Team")
        self.user.groups.add(group)
        other = User.objects.create_user(
            username="davother", email="other@test.com", password="pass"
        )
        other.groups.add(group)

        group_folder = tree.create_folder(self.user, "Shared", group=group)
        existing = tree.create_file(
            other,
            "report.txt",
            parent=group_folder,
            group=group,
        )

        group_res = FolderResource(f"/{GROUPS}/Shared", self.environ, group_folder)
        res = group_res.create_empty_resource("report.txt")
        self.assertEqual(res._file.pk, existing.pk)
        self.assertEqual(
            File.objects.filter(
                name="report.txt",
                parent=group_folder,
                deleted_at__isnull=True,
            ).count(),
            1,
        )

    def test_create_collection(self):
        self.res.create_collection("Sub")
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="Sub",
                parent=self.folder,
                node_type=File.NodeType.FOLDER,
            ).exists()
        )

    def test_delete_soft_deletes(self):
        self.res.delete()
        self.folder.refresh_from_db()
        self.assertIsNotNone(self.folder.deleted_at)

    def test_support_recursive_move(self):
        self.assertTrue(self.res.support_recursive_move(f"{HOME}/somewhere"))

    def test_support_recursive_delete(self):
        self.assertTrue(self.res.support_recursive_delete())

    def test_move_recursive(self):
        target = tree.create_folder(self.user, "Target")
        self.res.move_recursive(f"{HOME}/Target/Renamed")
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.name, "Renamed")
        self.assertEqual(self.folder.parent, target)

    def test_move_recursive_rename_in_place(self):
        """move_recursive with same parent only renames (no parent change)."""
        original_parent = self.folder.parent
        self.res.move_recursive(f"{HOME}/Renamed")
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.name, "Renamed")
        self.assertEqual(self.folder.parent, original_parent)

    def test_copy_move_single_copies(self):
        """copy_move_single always copies (used by WsgiDAV's copy flow)."""
        target = tree.create_folder(self.user, "Dest")
        self.res.copy_move_single(f"{HOME}/Dest/DocsCopy", is_move=False)
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="DocsCopy",
                parent=target,
                node_type=File.NodeType.FOLDER,
                deleted_at__isnull=True,
            ).exists()
        )
        # Original still exists
        self.folder.refresh_from_db()
        self.assertIsNone(self.folder.deleted_at)

    def test_copy_move_single_copies_the_whole_tree_once(self):
        """WsgiDAV's copy loop visits every descendant after the folder: the
        folder hook copies the tree in one go, and the visits that follow
        find it done instead of copying each child a second time."""
        child = tree.create_file(
            self.user, "child.txt", parent=self.folder, mime_type="text/plain"
        )
        target = tree.create_folder(self.user, "Dest")

        self.res.copy_move_single(f"{HOME}/Dest/DocsCopy", is_move=False)
        child_res = FileResource(f"{self.res.path}/child.txt", self.res.environ, child)
        child_res.copy_move_single(f"{HOME}/Dest/DocsCopy/child.txt", is_move=False)

        copy = File.objects.get(
            owner=self.user,
            name="DocsCopy",
            parent=target,
            node_type=File.NodeType.FOLDER,
            deleted_at__isnull=True,
        )
        self.assertEqual(
            list(File.objects.filter(parent=copy).values_list("name", flat=True)),
            ["child.txt"],
        )

    def test_a_depth_0_copy_creates_the_collection_without_its_members(self):
        tree.create_file(
            self.user, "child.txt", parent=self.folder, mime_type="text/plain"
        )
        target = tree.create_folder(self.user, "Dest")
        self.res.environ["HTTP_DEPTH"] = "0"

        self.res.copy_move_single(f"{HOME}/Dest/DocsCopy", is_move=False)

        copy = File.objects.get(name="DocsCopy", parent=target)
        self.assertFalse(File.objects.filter(parent=copy).exists())


class FolderResourceMoveStorageTests(TestCase):
    """Tests for FolderResource.move_recursive against real FileSystemStorage.

    Verifies that descendant content storage paths follow the move (which
    requires going through tree.move() rather than touching .parent
    directly).
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="davmove",
            email="dmv@test.com",
            password="pass",
        )
        self.environ = _make_environ(user=self.user)

    @tree_layout_only
    def test_move_recursive_migrates_descendant_content(self):
        """Moving a folder via WebDAV must update descendant content paths."""
        src = tree.create_folder(self.user, "Src")
        tree.create_folder(self.user, "Dest")
        note = tree.create_file(
            self.user,
            "note.txt",
            parent=src,
            content=ContentFile(b"hello", name="note.txt"),
        )
        old_name = note.content.name
        self.assertTrue(default_storage.is_file(old_name))

        res = FolderResource(f"{HOME}/Src", self.environ, src)
        with self.captureOnCommitCallbacks(execute=True):
            res.move_recursive(f"{HOME}/Dest/Src")

        note.refresh_from_db()
        new_content_name = note.content.name.replace("\\", "/")
        self.assertTrue(
            new_content_name.startswith("files/users/davmove/Dest/Src/"),
            f"Expected new path under Dest/Src/, got {new_content_name}",
        )
        self.assertTrue(default_storage.is_file(note.content.name))
        self.assertFalse(default_storage.is_file(old_name))

    @tree_layout_only
    def test_move_recursive_rename_collision_with_old_sibling(self):
        """MOVE /A/Sub -> /B/Target while /A/Target exists: renaming before
        moving collides with the sibling's directory on storage (os.rename
        refuses) while descendant content paths get rewritten anyway,
        leaving every child pointing at a path that was never created."""
        a = tree.create_folder(self.user, "A")
        b = tree.create_folder(self.user, "B")
        sub = tree.create_folder(self.user, "Sub", parent=a)
        tree.create_folder(self.user, "Target", parent=a)
        note = tree.create_file(
            self.user,
            "note.txt",
            parent=sub,
            content=ContentFile(b"payload", name="note.txt"),
        )

        res = FolderResource(f"{HOME}/A/Sub", self.environ, sub)
        with self.captureOnCommitCallbacks(execute=True):
            res.move_recursive(f"{HOME}/B/Target")

        sub.refresh_from_db()
        self.assertEqual(sub.name, "Target")
        self.assertEqual(sub.parent, b)
        note.refresh_from_db()
        blob = note.content.name
        self.assertTrue(default_storage.is_file(blob), f"missing blob at {blob}")
        with default_storage.open(blob, "rb") as f:
            self.assertEqual(f.read(), b"payload")
        # The colliding sibling's directory must be left alone.
        self.assertTrue(default_storage.is_dir("files/users/davmove/A/Target"))

    def test_move_file_with_rename_keeps_colliding_sibling(self):
        """MOVE /A/x.txt -> /B/y.txt while /A/y.txt exists must leave the
        sibling untouched and carry x's content to the destination."""
        a = tree.create_folder(self.user, "A")
        tree.create_folder(self.user, "B")
        x = tree.create_file(
            self.user,
            "x.txt",
            parent=a,
            content=ContentFile(b"xdata", name="x.txt"),
        )
        sibling = tree.create_file(
            self.user,
            "y.txt",
            parent=a,
            content=ContentFile(b"ydata", name="y.txt"),
        )

        res = FileResource(f"{HOME}/A/x.txt", self.environ, x)
        with self.captureOnCommitCallbacks(execute=True):
            res.copy_move_single(f"{HOME}/B/y.txt", is_move=True)

        x.refresh_from_db()
        self.assertEqual(x.name, "y.txt")
        self.assertEqual(x.path, "B/y.txt")
        with default_storage.open(x.content.name, "rb") as f:
            self.assertEqual(f.read(), b"xdata")
        sibling.refresh_from_db()
        with default_storage.open(sibling.content.name, "rb") as f:
            self.assertEqual(f.read(), b"ydata")


# ── FileResource ──────────────────────────────────────────────────────


class FileResourceTests(IsolatedMediaRootMixin, TestCase):
    """Tests for FileResource.

    Uses the real storage (not InMemoryStorage) because ``_StreamingWriteBuffer``
    writes through ``BlobStorage.staged_writer``. The root is isolated because
    one test walks it to prove an overwrite left no partial file behind.
    """

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            username="davfile", email="file@test.com", password="pass"
        )
        self.environ = _make_environ(user=self.user)
        content = ContentFile(b"hello world", name="test.txt")
        self.file = tree.create_file(
            self.user, "test.txt", content=content, mime_type="text/plain"
        )
        self.res = FileResource(f"{HOME}/test.txt", self.environ, self.file)

    def test_content_length(self):
        self.assertEqual(self.res.get_content_length(), 11)

    def test_content_type(self):
        self.assertEqual(self.res.get_content_type(), "text/plain")

    def test_timestamps(self):
        self.assertEqual(self.res.get_creation_date(), self.file.created_at.timestamp())
        self.assertEqual(self.res.get_last_modified(), self.file.updated_at.timestamp())

    def test_get_content(self):
        stream = self.res.get_content()
        data = stream.read()
        stream.close()
        self.assertEqual(data, b"hello world")

    def test_get_content_empty_file(self):
        empty = tree.create_file(self.user, "empty.txt", mime_type="text/plain")
        res = FileResource(f"{HOME}/empty.txt", self.environ, empty)
        stream = res.get_content()
        self.assertEqual(stream.read(), b"")

    def test_begin_end_write(self):
        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"new content")
        buf.close()  # WsgiDAV closes before end_write
        self.res.end_write(with_errors=False)

        self.file.refresh_from_db()
        self.assertEqual(self.file.size, 11)
        # Content was streamed directly to storage; read it back.
        storage = self.file.content.storage
        with storage.open(self.file.content.name, "rb") as f:
            self.assertEqual(f.read(), b"new content")

    def test_end_write_resets_has_thumbnail(self):
        """A streamed PUT must invalidate any cached thumbnail flag."""
        self.file.has_thumbnail = True
        self.file.save(update_fields=["has_thumbnail"])

        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"new content")
        buf.close()
        self.res.end_write(with_errors=False)

        self.file.refresh_from_db()
        self.assertFalse(self.file.has_thumbnail)

    def test_end_write_bumps_updated_at(self):
        """A streamed PUT must advance updated_at."""
        original_updated_at = self.file.updated_at

        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"new content")
        buf.close()
        self.res.end_write(with_errors=False)

        self.file.refresh_from_db()
        self.assertGreater(self.file.updated_at, original_updated_at)

    def test_a_lock_taken_during_the_upload_refuses_the_put(self):
        """The lock is asked again when the row is written, not only at PUT.

        A mounted client uploading a large file holds the window open for as
        long as the transfer takes; the browser editor that locks the file
        halfway through has to win.
        """
        holder = User.objects.create_user(
            username="davholder2", email="h2@test.com", password="pass"
        )
        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"new content")
        buf.close()
        now = timezone.now()
        File.objects.filter(pk=self.file.pk).update(
            locked_by=holder, locked_at=now, lock_expires_at=now + timedelta(minutes=5)
        )

        with self.assertRaises(DAVError) as caught:
            self.res.end_write(with_errors=False)
        self.assertEqual(caught.exception.value, HTTP_LOCKED)

        self.file.refresh_from_db()
        self.assertEqual(self.file.size, 11)
        with self.file.content.storage.open(self.file.content.name, "rb") as fh:
            self.assertEqual(fh.read(), b"hello world")

    def test_if_match_is_carried_through_the_upload(self):
        """The precondition the request was admitted under decides the write.

        WsgiDAV checks ``If-Match`` against the ETag when the request arrives,
        which says nothing about the minutes the upload then takes. Carrying
        the version it matched into the conditional write is what makes the
        promise hold for the whole transfer.
        """
        res = FileResource(
            f"{HOME}/test.txt",
            _make_environ(user=self.user, HTTP_IF_MATCH=f'"{self.res.get_etag()}"'),
            File.objects.get(pk=self.file.pk),
        )
        buf = res.begin_write(content_type="text/plain")
        buf.write(b"my upload")
        buf.close()
        update_content(
            File.objects.get(pk=self.file.pk),
            ContentFile(b"somebody else's save", name="test.txt"),
            name="test.txt",
        )

        with self.assertRaises(DAVError) as caught:
            res.end_write(with_errors=False)
        self.assertEqual(caught.exception.value, HTTP_PRECONDITION_FAILED)

        self.file.refresh_from_db()
        with self.file.content.storage.open(self.file.content.name, "rb") as fh:
            self.assertEqual(fh.read(), b"somebody else's save")

    def test_without_if_match_a_concurrent_save_is_overwritten(self):
        """No precondition, no refusal: a plain PUT is still last-write-wins."""
        buf = self.res.begin_write(content_type="text/plain")
        buf.write(b"my upload")
        buf.close()
        update_content(
            File.objects.get(pk=self.file.pk),
            ContentFile(b"somebody else's save", name="test.txt"),
            name="test.txt",
        )
        self.res.end_write(with_errors=False)

        self.file.refresh_from_db()
        with self.file.content.storage.open(self.file.content.name, "rb") as fh:
            self.assertEqual(fh.read(), b"my upload")

    def test_end_write_with_errors_on_new_file(self):
        new = tree.create_file(self.user, "fail.txt", mime_type="text/plain")
        res = FileResource(f"{HOME}/fail.txt", self.environ, new)
        buf = res.begin_write()
        buf.write(b"data")
        buf.close()
        res.end_write(with_errors=True)
        # New file (size=None) should be hard-deleted
        self.assertFalse(File.objects.filter(pk=new.pk).exists())

    def test_end_write_with_errors_on_existing_file(self):
        """Existing file (size != None) is kept on write error."""
        self.res.begin_write()
        self.res.end_write(with_errors=True)
        self.file.refresh_from_db()
        self.assertTrue(File.objects.filter(pk=self.file.pk).exists())

    def test_end_write_rejects_partial_upload(self):
        """Incomplete transfer (size < Content-Length) must not save."""
        from wsgidav.dav_error import DAVError

        new = tree.create_file(self.user, "partial.txt", mime_type="text/plain")
        # Simulate Content-Length = 1000 but only 100 bytes received
        env = _make_environ(user=self.user, CONTENT_LENGTH="1000")
        res = FileResource(f"{HOME}/partial.txt", env, new)
        buf = res.begin_write()
        buf.write(b"x" * 100)
        buf.close()
        with self.assertRaises(DAVError):
            res.end_write(with_errors=False)
        # New file (size=None) should be hard-deleted
        self.assertFalse(File.objects.filter(pk=new.pk).exists())

    def test_copy_move_single_resolves_parent_despite_double_slash(self):
        """WsgiDAV normalizes collection destinations with a trailing slash,
        so child destinations arrive as '/Dest//name' during folder copies.
        The empty segment must not break parent resolution (the copy would
        silently land at the root)."""
        target = tree.create_folder(self.user, "Dest")
        self.res.copy_move_single(f"{HOME}/Dest//copy.txt", is_move=False)
        copy = File.objects.get(
            owner=self.user, name="copy.txt", deleted_at__isnull=True
        )
        self.assertEqual(copy.parent, target)

    def test_begin_write_preserves_current_blob(self):
        """An in-progress overwrite must not touch the current blob: a
        concurrent GET (or a failed upload) would otherwise see truncated
        content."""
        buf = self.res.begin_write()
        buf.write(b"incoming data")
        with self.file.content.storage.open(self.file.content.name, "rb") as f:
            self.assertEqual(f.read(), b"hello world")
        buf.abort()

    def test_end_write_with_errors_preserves_existing_content(self):
        """A failed overwrite PUT must leave the previous content intact."""
        buf = self.res.begin_write()
        buf.write(b"partial upload")
        buf.close()
        self.res.end_write(with_errors=True)
        self.file.refresh_from_db()
        with self.file.content.storage.open(self.file.content.name, "rb") as f:
            self.assertEqual(f.read(), b"hello world")

    def test_rejected_partial_overwrite_preserves_existing_content(self):
        """An overwrite rejected as incomplete (Content-Length mismatch)
        must leave the previous content intact."""
        from wsgidav.dav_error import DAVError

        env = _make_environ(user=self.user, CONTENT_LENGTH="100")
        res = FileResource(f"{HOME}/test.txt", env, self.file)
        buf = res.begin_write()
        buf.write(b"x" * 10)
        buf.close()
        with self.assertRaises(DAVError):
            res.end_write(with_errors=False)
        self.file.refresh_from_db()
        with self.file.content.storage.open(self.file.content.name, "rb") as f:
            self.assertEqual(f.read(), b"hello world")

    @tree_layout_only
    def test_an_upload_refused_because_its_folder_moved_leaves_no_partial_file(self):
        """Its bytes wait outside the user's tree: the rename does not carry
        them into the renamed folder, where the sync would adopt them."""
        docs = tree.create_folder(self.user, "Docs")
        f = tree.create_file(
            self.user, "a.txt", parent=docs, content=ContentFile(b"old", name="a.txt")
        )
        res = FileResource(f"{HOME}/Docs/a.txt", self.environ, f)
        buf = res.begin_write()
        buf.write(b"new")
        buf.close()
        with self.captureOnCommitCallbacks(execute=True):
            tree.rename(docs, "Archive")

        with self.assertRaises(DAVError) as refused:
            res.end_write(with_errors=False)

        self.assertEqual(refused.exception.value, 409)
        self.assertEqual(sorted(self._files_on_disk()), ["a.txt", "test.txt"])

    @tree_layout_only
    def test_an_upload_whose_file_was_trashed_meanwhile_is_refused(self):
        """Its bytes are staged under the file's live path, which the trash
        freed for the next file of that name."""
        buf = self.res.begin_write()
        buf.write(b"new")
        buf.close()
        with self.captureOnCommitCallbacks(execute=True):
            trash.soft_delete(File.objects.get(pk=self.file.pk), acting_user=self.user)

        with self.assertRaises(DAVError) as refused:
            self.res.end_write(with_errors=False)

        self.assertEqual(refused.exception.value, 409)
        self.file.refresh_from_db()
        self.assertEqual(
            self.file.content.name, f"trash/users/davfile/{self.file.uuid}/test.txt"
        )
        with self.file.content.open("rb") as handle:
            self.assertEqual(handle.read(), b"hello world")
        self.assertEqual(self._files_on_disk(), [])

    @tree_layout_only
    def test_successful_overwrite_leaves_single_file_on_disk(self):
        """After a completed overwrite no temp/partial files may remain."""
        buf = self.res.begin_write()
        buf.write(b"new content")
        buf.close()
        self.res.end_write(with_errors=False)
        self.assertEqual(self._files_on_disk(), ["test.txt"])

    def _files_on_disk(self):
        """The names of the tree's blobs, once no staged write is left either."""
        leftover = default_storage.purge_staged(timezone.now() + timedelta(days=1))
        self.assertEqual(leftover, 0, "a staged write was left behind")
        return sorted(
            posixpath.basename(blob.name)
            for blob in default_storage.iter_blobs("files")
        )

    @local_storage_only
    def test_a_publish_the_disk_refuses_leaves_no_partial_file(self):
        """wsgidav calls end_write once: a ``.part`` left behind by a failed
        last write is never cleaned up, and the sync adopts it as a file."""
        buf = self.res.begin_write()
        buf.write(b"new content")
        buf.close()

        disk_full = OSError(errno.ENOSPC, "No space left on device")
        with (
            mock.patch(
                "workspace.common.storage.local.os.write", side_effect=disk_full
            ),
            self.assertRaises(OSError),
        ):
            self.res.end_write(with_errors=False)

        self.assertEqual(self._files_on_disk(), ["test.txt"])
        self.file.refresh_from_db()
        self.assertEqual(self.file.size, 11)
        with self.file.content.storage.open(self.file.content.name, "rb") as f:
            self.assertEqual(f.read(), b"hello world")

    @tree_layout_only
    def test_a_database_error_before_the_publish_leaves_no_partial_file(self):
        buf = self.res.begin_write()
        buf.write(b"new content")
        buf.close()

        with (
            mock.patch(
                "workspace.files.webdav.resources.replace_content_storage",
                side_effect=DatabaseError("the database went away"),
            ),
            self.assertRaises(DatabaseError),
        ):
            self.res.end_write(with_errors=False)

        self.assertEqual(self._files_on_disk(), ["test.txt"])

    def test_end_write_accepts_complete_upload(self):
        """Complete transfer (size == Content-Length) must save."""
        env = _make_environ(user=self.user, CONTENT_LENGTH="5")
        res = FileResource(f"{HOME}/test.txt", env, self.file)
        buf = res.begin_write()
        buf.write(b"hello")
        buf.close()
        res.end_write(with_errors=False)
        self.file.refresh_from_db()
        self.assertEqual(self.file.size, 5)

    def test_delete_soft_deletes(self):
        self.res.delete()
        self.file.refresh_from_db()
        self.assertIsNotNone(self.file.deleted_at)

    def test_delete_noop_after_move(self):
        """After copy_move_single(is_move=True), delete() is a no-op."""
        tree.create_folder(self.user, "Dest")
        self.res.copy_move_single(f"{HOME}/Dest/test.txt", is_move=True)
        self.res.delete()  # should be a no-op
        self.file.refresh_from_db()
        self.assertIsNone(self.file.deleted_at)

    def test_copy_move_single_move(self):
        folder = tree.create_folder(self.user, "Target")
        self.res.copy_move_single(f"{HOME}/Target/moved.txt", is_move=True)
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "moved.txt")
        self.assertEqual(self.file.parent, folder)

    def test_copy_move_single_move_rename_in_place(self):
        """copy_move_single(is_move=True) with same parent only renames."""
        original_parent = self.file.parent
        self.res.copy_move_single(f"{HOME}/renamed.txt", is_move=True)
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "renamed.txt")
        self.assertEqual(self.file.parent, original_parent)
        # Bytes follow the rename.
        self.assertTrue(default_storage.is_file(self.file.content.name))

    @tree_layout_only
    def test_copy_move_single_move_migrates_content_storage(self):
        """A WebDAV MOVE on a file must migrate its bytes on disk.

        Regression: bypassing tree.move() left the bytes at the old
        storage path while the DB row pointed at the new parent - subsequent
        reads served stale storage state.
        """
        tree.create_folder(self.user, "Target")
        old_name = self.file.content.name
        self.assertTrue(default_storage.is_file(old_name))

        with self.captureOnCommitCallbacks(execute=True):
            self.res.copy_move_single(f"{HOME}/Target/moved.txt", is_move=True)
        self.file.refresh_from_db()

        # New content.name must reflect the new parent.
        new_content_name = self.file.content.name.replace("\\", "/")
        self.assertIn("Target/", new_content_name)
        # And the bytes must actually live there.
        self.assertTrue(default_storage.is_file(self.file.content.name))
        self.assertFalse(default_storage.is_file(old_name))

    def test_copy_move_single_copy(self):
        folder = tree.create_folder(self.user, "CopyDest")
        self.res.copy_move_single(f"{HOME}/CopyDest/copy.txt", is_move=False)
        copy = File.objects.get(
            owner=self.user,
            name="copy.txt",
            parent=folder,
            deleted_at__isnull=True,
        )
        self.assertEqual(copy.node_type, File.NodeType.FILE)
        # Original unchanged
        self.file.refresh_from_db()
        self.assertEqual(self.file.name, "test.txt")

    def test_support_etag(self):
        self.assertTrue(self.res.support_etag())

    def test_get_etag(self):
        etag = self.res.get_etag()
        self.assertIn(str(self.file.uuid), etag)

    def test_support_recursive_move_false(self):
        self.assertFalse(self.res.support_recursive_move(f"{HOME}/x"))

    def test_support_content_length(self):
        self.assertTrue(self.res.support_content_length())


class WebDavQuarantineTests(TestCase):
    """FileResource.get_content must consult the malware scan policy."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="davquar", email="quar@test.com", password="pass"
        )
        self.environ = _make_environ(user=self.user)
        content = ContentFile(b"hello world", name="test.txt")
        self.file = tree.create_file(
            self.user, "test.txt", content=content, mime_type="text/plain"
        )
        FileScan.objects.create(
            file=self.file,
            status=FileScan.Status.INFECTED,
            signature="Unit.Test",
            scanned_at="2026-08-30T12:00:00Z",
        )
        self.res = FileResource(f"{HOME}/test.txt", self.environ, self.file)

    @override_settings(
        FILES_MALWARE_SCAN_ENABLED=True, FILES_MALWARE_ON_DETECTION="block"
    )
    def test_get_content_refuses_a_quarantined_file(self):
        from wsgidav.dav_error import HTTP_FORBIDDEN, DAVError

        with self.assertRaises(DAVError) as ctx:
            self.res.get_content()
        self.assertEqual(ctx.exception.value, HTTP_FORBIDDEN)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=False)
    def test_get_content_serves_the_file_when_scanning_is_off(self):
        stream = self.res.get_content()
        try:
            self.assertEqual(stream.read(), b"hello world")
        finally:
            stream.close()


# ── Helpers ───────────────────────────────────────────────────────────


class DestParentTests(TestCase):
    """Where a MOVE or COPY destination is allowed to sit."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="davrp", email="rp@test.com", password="pass"
        )

    def _refused(self, parts):
        with self.assertRaises(DAVError) as raised:
            _dest_parent(self.user, parts, "MOVE")
        return raised.exception.value

    def test_the_personal_root_is_no_folder_row(self):
        self.assertIsNone(_dest_parent(self.user, [PERSONAL], "MOVE"))

    def test_single_folder(self):
        folder = tree.create_folder(self.user, "A")
        self.assertEqual(_dest_parent(self.user, [PERSONAL, "A"], "MOVE"), folder)

    def test_nested_folders(self):
        a = tree.create_folder(self.user, "A")
        b = tree.create_folder(self.user, "B", parent=a)
        self.assertEqual(_dest_parent(self.user, [PERSONAL, "A", "B"], "MOVE"), b)

    def test_a_group_folder(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = tree.create_folder(self.user, "Team", group=team)
        self.assertEqual(_dest_parent(self.user, [GROUPS, "Team"], "MOVE"), root)

    def test_nothing_is_put_in_the_folders_of_the_layout(self):
        for parts in ([], [GROUPS], [SHARED], ["Elsewhere"]):
            with self.subTest(parts=parts):
                self.assertEqual(self._refused(parts), HTTP_FORBIDDEN)

    def test_a_missing_folder_is_a_conflict_not_the_personal_root(self):
        self.assertEqual(self._refused([PERSONAL, "X"]), HTTP_CONFLICT)
        self.assertEqual(self._refused([SHARED, "X"]), HTTP_CONFLICT)

    def test_file_not_treated_as_folder(self):
        tree.create_file(self.user, "f.txt", mime_type="text/plain")
        self.assertEqual(self._refused([PERSONAL, "f.txt"]), HTTP_CONFLICT)

    def test_deleted_folder_not_resolved(self):
        folder = tree.create_folder(self.user, "Del")
        trash.trash_subtree(folder)
        self.assertEqual(self._refused([PERSONAL, "Del"]), HTTP_CONFLICT)


class StreamingWriteBufferTests(TestCase):
    """Tests for _StreamingWriteBuffer direct-to-storage writer."""

    def _make_buf(self, name="test.bin", flush_size=1024):
        import tempfile

        self._tmpdir = tempfile.mkdtemp()
        writer = BlobStorage(location=self._tmpdir).staged_writer(name)
        return _StreamingWriteBuffer(writer, flush_size), os.path.join(
            self._tmpdir, name
        )

    def tearDown(self):
        import shutil

        if hasattr(self, "_tmpdir"):
            shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_write_and_finalize(self):
        buf, path = self._make_buf()
        buf.write(b"hello ")
        buf.write(b"world")
        buf.close()  # no-op, like wsgidav does
        buf.finalize()
        self.assertEqual(buf.size, 11)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"hello world")

    def test_writelines(self):
        buf, path = self._make_buf()
        buf.writelines([b"a", b"b", b"c"])
        buf.finalize()
        self.assertEqual(buf.size, 3)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"abc")

    def test_flush_on_threshold(self):
        """Data is flushed to disk when the buffer reaches flush_size."""
        buf, path = self._make_buf(flush_size=8)
        buf.write(b"1234")  # 4 bytes, below threshold
        # File may be empty or contain data depending on OS buffering,
        # but total size is tracked.
        buf.write(b"5678ABCD")  # 12 bytes total, triggers flush
        buf.finalize()
        self.assertEqual(buf.size, 12)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"12345678ABCD")

    def test_abort_deletes_file(self):
        buf, path = self._make_buf()
        buf.write(b"partial data")
        buf.abort()
        self.assertFalse(os.path.exists(path))
        leftovers = [name for _, _, names in os.walk(self._tmpdir) for name in names]
        self.assertEqual(leftovers, [])

    def test_content_hash_covers_every_byte(self):
        from workspace.files.services.content_hash import new_hasher

        buf, _path = self._make_buf(flush_size=4)
        buf.write(b"0123456789")
        buf.finalize()

        expected = new_hasher()
        expected.update(b"0123456789")
        self.assertEqual(buf.content_hash, expected.hexdigest())


# ── Lock storage selection ────────────────────────────────────────────


class LockStorageBuilderTests(TestCase):
    """Tests for ``_build_lock_storage`` backend selection.

    Instantiation only: ``LockStorageRedis`` stores its connection params
    and opens the connection lazily via ``.open()``, so these tests don't
    need an actual Redis instance.
    """

    def _build(self):
        from workspace.files.webdav.app import _build_lock_storage

        return _build_lock_storage()

    @override_settings(WEBDAV_LOCK_STORAGE_URL=None)
    def test_dev_fallback_is_in_memory(self):
        from wsgidav.lock_man.lock_storage import LockStorageDict

        storage = self._build()
        self.assertIsInstance(storage, LockStorageDict)

    @override_settings(WEBDAV_LOCK_STORAGE_URL="redis://localhost:6379/3")
    def test_redis_basic_url(self):
        from wsgidav.lock_man.lock_storage_redis import LockStorageRedis

        storage = self._build()
        self.assertIsInstance(storage, LockStorageRedis)
        self.assertEqual(storage._redis_host, "localhost")
        self.assertEqual(storage._redis_port, 6379)
        self.assertEqual(storage._redis_db, 3)
        self.assertIsNone(storage._redis_password)

    @override_settings(WEBDAV_LOCK_STORAGE_URL="redis://:s3cret@redis.internal:6380/3")
    def test_redis_with_password_and_custom_port(self):
        from wsgidav.lock_man.lock_storage_redis import LockStorageRedis

        storage = self._build()
        self.assertIsInstance(storage, LockStorageRedis)
        self.assertEqual(storage._redis_host, "redis.internal")
        self.assertEqual(storage._redis_port, 6380)
        self.assertEqual(storage._redis_db, 3)
        self.assertEqual(storage._redis_password, "s3cret")

    @override_settings(WEBDAV_LOCK_STORAGE_URL="redis://example.com/0")
    def test_redis_defaults_when_port_omitted(self):
        from wsgidav.lock_man.lock_storage_redis import LockStorageRedis

        storage = self._build()
        self.assertIsInstance(storage, LockStorageRedis)
        self.assertEqual(storage._redis_host, "example.com")
        self.assertEqual(storage._redis_port, 6379)
        self.assertEqual(storage._redis_db, 0)


class CreateWebdavAppTests(TestCase):
    """Smoke tests for the WsgiDAV app factory."""

    @override_settings(WEBDAV_LOCK_STORAGE_URL=None)
    def test_factory_returns_app_with_lock_manager(self):
        """Dev fallback: app is built and locking is enabled (DAV level 2)."""
        from workspace.files.webdav.app import create_webdav_app

        app = create_webdav_app()
        # With a LockStorageDict the lock manager must be present so that
        # OPTIONS advertises ``DAV: 1,2``.
        provider = app.provider_map["/"]
        self.assertIsNotNone(provider.lock_manager)


class RequestSignalsTests(SimpleTestCase):
    """/dav is served outside Django's handler, so the app sends the request
    signals itself: they are what closes the request's connections."""

    def test_a_client_gone_mid_response_still_finishes_the_request(self):
        from workspace.files.webdav.app import _RequestSignals

        finished = mock.Mock()
        request_finished.connect(finished)
        self.addCleanup(request_finished.disconnect, finished)

        def dav_app(environ, start_response):
            yield b"first"
            yield b"second"

        response = served_in_test(_RequestSignals(dav_app))({}, mock.Mock())
        next(response)
        response.close()

        finished.assert_called_once()


# ── Integration (full WSGI stack) ─────────────────────────────────────


def _basic_auth_header(username, password):
    cred = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {cred}"


class WebDAVIntegrationTests(TestCase):
    """End-to-end tests hitting the WsgiDAV app through the WSGI dispatch.

    Uses a real FileSystemStorage (not InMemoryStorage) because
    ``_StreamingWriteBuffer`` needs ``storage.path()``.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from workspace.files.webdav.app import create_webdav_app

        cls._app = served_in_test(create_webdav_app())

    def setUp(self):
        # DAV logins are cached per username and password, which tests reuse:
        # a cached login from an earlier test names a user it rolled back.
        clear_auth_cache()
        self.user = User.objects.create_user(
            username="davint", email="int@test.com", password="pass123"
        )
        self.auth = _basic_auth_header("davint", "pass123")

    # ── helpers ──

    def _request(self, method, path, body=b"", headers=None, content_length=None):
        """Send a raw WSGI request to the WebDAV app and return (status, headers, body).

        ``content_length`` overrides the announced Content-Length to
        simulate interrupted transfers (body shorter than announced).
        """
        env = {
            "REQUEST_METHOD": method,
            "SCRIPT_NAME": "/dav",
            "PATH_INFO": path,
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "REMOTE_ADDR": "192.0.2.1",
            "HTTP_HOST": "testserver",
            "wsgi.input": io.BytesIO(body),
            "wsgi.errors": io.BytesIO(),
            "wsgi.url_scheme": "http",
            "CONTENT_LENGTH": (
                str(len(body)) if content_length is None else content_length
            ),
        }
        if headers:
            for key, value in headers.items():
                wsgi_key = "HTTP_" + key.upper().replace("-", "_")
                env[wsgi_key] = value
        # Authorization goes into HTTP_AUTHORIZATION
        if "HTTP_AUTHORIZATION" not in env and self.auth:
            env["HTTP_AUTHORIZATION"] = self.auth
        # CONTENT_TYPE from headers
        if headers and "Content-Type" in headers:
            env["CONTENT_TYPE"] = headers["Content-Type"]

        captured = {"status": None, "headers": []}

        def start_response(status, response_headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = response_headers

        result = self._app(env, start_response)
        body_out = b"".join(result)
        if hasattr(result, "close"):
            result.close()

        status_code = int(captured["status"].split(" ", 1)[0])
        return status_code, dict(captured["headers"]), body_out

    # ── auth ──

    def test_unauthenticated_returns_401(self):
        self.auth = None
        code, _, _ = self._request("PROPFIND", "/", headers={"Depth": "0"})
        self.assertEqual(code, 401)

    def test_wrong_password_returns_401(self):
        self.auth = _basic_auth_header("davint", "wrong")
        code, _, _ = self._request("PROPFIND", "/", headers={"Depth": "0"})
        self.assertEqual(code, 401)

    def test_too_many_wrong_passwords_get_a_429(self):
        right = self.auth
        for n in range(FROM_ONE_NETWORK):
            self.auth = _basic_auth_header("davint", f"wrong-{n}")
            self._request("PROPFIND", "/", headers={"Depth": "0"})

        self.auth = right
        code, headers, _ = self._request("PROPFIND", "/", headers={"Depth": "0"})

        self.assertEqual(code, 429)
        self.assertEqual(headers["Retry-After"], str(WINDOW))

    # ── PROPFIND ──

    def test_propfind_root_empty(self):
        code, _, body = self._request("PROPFIND", "/", headers={"Depth": "0"})
        self.assertEqual(code, 207)

    def test_propfind_infinite_depth_is_refused(self):
        """Depth: infinity would build the multistatus of the whole library
        in the worker's memory; RFC 4918 lets a server refuse it."""
        tree.create_folder(self.user, "F1")
        code, _, body = self._request("PROPFIND", "/", headers={"Depth": "infinity"})
        self.assertEqual(code, 403)
        self.assertIn(b"propfind-finite-depth", body)

    def test_propfind_without_depth_is_refused_as_infinite(self):
        """RFC 4918 9.1: a PROPFIND with no Depth header means infinity."""
        code, _, body = self._request("PROPFIND", "/")
        self.assertEqual(code, 403)
        self.assertIn(b"propfind-finite-depth", body)

    def test_propfind_infinite_depth_still_challenges_anonymous_clients(self):
        self.auth = None
        code, _, _ = self._request("PROPFIND", "/", headers={"Depth": "infinity"})
        self.assertEqual(code, 401)

    def test_propfind_personal_root_lists_members(self):
        tree.create_folder(self.user, "F1")
        tree.create_file(self.user, "a.txt", mime_type="text/plain")
        code, _, body = self._request("PROPFIND", HOME, headers={"Depth": "1"})
        self.assertEqual(code, 207)
        body_str = body.decode("utf-8", errors="replace")
        self.assertIn("F1", body_str)
        self.assertIn("a.txt", body_str)

    def test_propfind_excludes_deleted(self):
        f = tree.create_file(self.user, "gone.txt", mime_type="text/plain")
        trash.trash_subtree(f)
        code, _, body = self._request("PROPFIND", HOME, headers={"Depth": "1"})
        self.assertEqual(code, 207)
        self.assertNotIn(b"gone.txt", body)

    def test_propfind_root_has_timestamps(self):
        """The root response must expose ``getlastmodified`` and ``creationdate``.

        Without these, ``davfs2`` rejects the directory cache (readdir
        → EINVAL, open(O_CREAT) on any child → EIO).  Other WebDAV
        clients tolerate the omission, but the ``davfs2`` Linux mount
        client does not.
        """
        # Depth: 0 - only the root entry is returned, so any match
        # belongs to the root collection.
        code, _, body = self._request("PROPFIND", "/", headers={"Depth": "0"})
        self.assertEqual(code, 207)
        self.assertIn(b"getlastmodified", body)
        self.assertIn(b"creationdate", body)

    def test_propfind_root_has_non_empty_displayname(self):
        """Root must expose a non-empty ``displayname``.

        Windows Mini-Redirector shows a blank entry in Explorer when the
        root's displayname is empty (WsgiDAV's default for an empty
        basename).
        """
        code, _, body = self._request("PROPFIND", "/", headers={"Depth": "0"})
        self.assertEqual(code, 207)
        body_str = body.decode("utf-8", errors="replace")
        self.assertNotIn("<D:displayname></D:displayname>", body_str)
        self.assertNotIn("<D:displayname/>", body_str)

    def test_request_releases_its_database_connection(self):
        """The connection a request used is closed once its response is served.

        /dav is served outside Django's handler, which is what closes a
        request's connection: under gevent each request has its own, and one
        left open stays until a garbage collection finds it.
        """
        from workspace.files.webdav.app import create_webdav_app

        # Without served_in_test, which silences the receiver this is about:
        # the patched close records the call and leaves the connection open.
        self._app = create_webdav_app()
        events = []

        def record_query(execute, sql, params, many, context):
            events.append("query")
            return execute(sql, params, many, context)

        def record_close(wrapper):
            events.append("close")

        with (
            patch.object(
                BaseDatabaseWrapper, "close_if_unusable_or_obsolete", record_close
            ),
            connection.execute_wrapper(record_query),
        ):
            code, _, _ = self._request("PROPFIND", "/", headers={"Depth": "1"})

        self.assertEqual(code, 207)
        self.assertIn("query", events)
        # Before the first query, authentication included: a connection the
        # database dropped must not answer it.
        self.assertEqual(events[0], "close")
        self.assertEqual(events[-1], "close")

    def test_lock_response_content_type_is_xml(self):
        """LOCK response Content-Type must be a valid media type.

        davfs2 treats a malformed one as a fatal protocol error, abandons
        the resource it just locked and returns EIO on the ``open(O_CREAT)``
        that follows - which wsgidav 4.3.3 caused by sending
        ``application; charset=utf-8``.
        """
        code, headers, _ = self._request(
            "LOCK",
            f"{HOME}/locked.txt",
            body=_LOCK_BODY,
            headers={"Content-Type": "application/xml", "Timeout": "Second-180"},
        )
        self.assertIn(code, (200, 201))
        ct = headers.get("Content-Type") or headers.get("content-type")
        self.assertIsNotNone(ct, f"no Content-Type in {headers!r}")
        # Must have a valid type/subtype
        self.assertIn("/", ct.split(";")[0], f"Content-Type missing subtype: {ct!r}")

    def test_etag_header_is_quoted(self):
        """The HTTP ``ETag:`` response header must be a quoted-string.

        Per RFC 7232 §2.3 + RFC 4918, ``ETag`` is a quoted entity-tag.
        Cyberduck and Office Online refuse to cache responses whose
        ETag header is unquoted.

        WsgiDAV adds the quotes when serializing the header (and
        rejects ``get_etag()`` results that already contain quotes via
        ``util.checked_etag``), but this test pins the contract from
        the wire side so a regression in either layer surfaces.
        """
        tree.create_file(self.user, "tagged.txt", mime_type="text/plain")
        code, headers, _ = self._request("HEAD", f"{HOME}/tagged.txt")
        self.assertEqual(code, 200)
        etag = headers.get("ETag") or headers.get("Etag") or headers.get("etag")
        self.assertIsNotNone(etag, f"no ETag header in {headers!r}")
        self.assertTrue(
            etag.startswith('"') and etag.endswith('"'),
            f"ETag header must be a quoted-string, got {etag!r}",
        )

    # ── MKCOL ──

    def test_mkcol_creates_folder(self):
        code, _, _ = self._request("MKCOL", f"{HOME}/NewFolder/")
        self.assertEqual(code, 201)
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="NewFolder",
                node_type=File.NodeType.FOLDER,
            ).exists()
        )

    def test_mkcol_nested(self):
        tree.create_folder(self.user, "Parent")
        code, _, _ = self._request("MKCOL", f"{HOME}/Parent/Child/")
        self.assertEqual(code, 201)
        parent = File.objects.get(owner=self.user, name="Parent")
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="Child",
                parent=parent,
            ).exists()
        )

    # ── PUT / GET ──

    def test_put_creates_file(self):
        code, _, _ = self._request(
            "PUT",
            f"{HOME}/hello.txt",
            body=b"Hello!",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(code, 201)
        f = File.objects.get(owner=self.user, name="hello.txt")
        self.assertEqual(f.size, 6)

    def test_a_typescript_source_put_is_typescript(self):
        code, _, _ = self._request(
            "PUT",
            f"{HOME}/app.ts",
            body=b"export function greet(name: string): string {\n  return name;\n}\n",
        )

        self.assertEqual(code, 201)
        self.assertEqual(
            File.objects.get(owner=self.user, name="app.ts").type, "typescript"
        )

    def test_a_binary_put_named_ts_is_the_mpeg_stream(self):
        # The 0x47 sync byte every 188 bytes, around bytes no text holds.
        packet = b"\x47\x40\x00\x10" + bytes(range(184))
        code, _, _ = self._request("PUT", f"{HOME}/clip.ts", body=packet * 40)

        self.assertEqual(code, 201)
        self.assertEqual(
            File.objects.get(owner=self.user, name="clip.ts").type, "mpegts"
        )

    def test_a_put_whose_content_detection_fails_is_still_written(self):
        """The sniff only picks between the formats a name allows: when it
        fails, the name decides and the upload lands."""
        with patch(
            "workspace.files.services.detection.detect_from_stream",
            side_effect=RuntimeError("model unavailable"),
        ):
            code, _, _ = self._request("PUT", f"{HOME}/app.ts", body=b"let x = 1;\n")

        self.assertEqual(code, 201)
        f = File.objects.get(owner=self.user, name="app.ts")
        self.assertEqual((f.size, f.type), (11, "mpegts"))

    def test_get_returns_content(self):
        content = ContentFile(b"file data here", name="data.txt")
        tree.create_file(self.user, "data.txt", content=content, mime_type="text/plain")
        code, hdrs, body = self._request("GET", f"{HOME}/data.txt")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"file data here")

    def test_put_overwrite(self):
        content = ContentFile(b"old", name="ow.txt")
        tree.create_file(self.user, "ow.txt", content=content, mime_type="text/plain")
        code, _, _ = self._request("PUT", f"{HOME}/ow.txt", body=b"new content")
        self.assertEqual(code, 204)
        f = File.objects.get(owner=self.user, name="ow.txt", deleted_at__isnull=True)
        self.assertEqual(f.size, 11)

    def test_put_in_subfolder(self):
        tree.create_folder(self.user, "Sub")
        code, _, _ = self._request("PUT", f"{HOME}/Sub/note.txt", body=b"note")
        self.assertEqual(code, 201)
        parent = File.objects.get(owner=self.user, name="Sub")
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="note.txt",
                parent=parent,
            ).exists()
        )

    # ── DELETE ──

    def test_delete_file(self):
        tree.create_file(self.user, "del.txt", mime_type="text/plain")
        code, _, _ = self._request("DELETE", f"{HOME}/del.txt")
        self.assertEqual(code, 204)
        f = File.objects.get(owner=self.user, name="del.txt")
        self.assertIsNotNone(f.deleted_at)

    def test_delete_folder(self):
        folder = tree.create_folder(self.user, "RmDir")
        tree.create_file(self.user, "inside.txt", parent=folder, mime_type="text/plain")
        code, _, _ = self._request("DELETE", f"{HOME}/RmDir/")
        self.assertEqual(code, 204)
        folder.refresh_from_db()
        self.assertIsNotNone(folder.deleted_at)

    def test_delete_nonexistent_returns_404(self):
        code, _, _ = self._request("DELETE", f"{HOME}/nope.txt")
        self.assertEqual(code, 404)

    # ── MOVE ──

    def test_move_file(self):
        content = ContentFile(b"move me", name="src.txt")
        tree.create_file(self.user, "src.txt", content=content, mime_type="text/plain")
        tree.create_folder(self.user, "Dest")

        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/src.txt",
            headers={"Destination": f"{DAV_HOME}/Dest/src.txt"},
        )
        self.assertIn(code, (201, 204))

        # Old location gone
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="src.txt",
                parent__isnull=True,
                deleted_at__isnull=True,
            ).exists()
        )
        # New location exists
        dest = File.objects.get(owner=self.user, name="Dest")
        moved = File.objects.get(
            owner=self.user,
            name="src.txt",
            parent=dest,
            deleted_at__isnull=True,
        )
        self.assertEqual(moved.size, 7)

    def test_move_folder(self):
        folder = tree.create_folder(self.user, "ToMove")
        tree.create_file(
            self.user,
            "child.txt",
            parent=folder,
            content=ContentFile(b"c", name="child.txt"),
        )
        tree.create_folder(self.user, "Into")

        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/ToMove/",
            headers={"Destination": f"{DAV_HOME}/Into/ToMove/"},
        )
        self.assertIn(code, (201, 204))
        into = File.objects.get(owner=self.user, name="Into")
        moved = File.objects.get(
            owner=self.user,
            name="ToMove",
            parent=into,
            deleted_at__isnull=True,
        )
        # Child should follow
        self.assertTrue(
            File.objects.filter(
                parent=moved, name="child.txt", deleted_at__isnull=True
            ).exists()
        )

    def test_move_file_rename_in_place(self):
        """MOVE with same parent and new name = rename."""
        content = ContentFile(b"data", name="old.txt")
        tree.create_file(self.user, "old.txt", content=content, mime_type="text/plain")
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/old.txt",
            headers={"Destination": f"{DAV_HOME}/new.txt"},
        )
        self.assertIn(code, (201, 204))
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="old.txt",
                deleted_at__isnull=True,
            ).exists()
        )
        renamed = File.objects.get(
            owner=self.user,
            name="new.txt",
            deleted_at__isnull=True,
        )
        self.assertIsNone(renamed.parent)

    def test_move_folder_rename_in_place(self):
        """MOVE on a folder with same parent and new name = rename."""
        tree.create_folder(self.user, "Old")
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/Old/",
            headers={"Destination": f"{DAV_HOME}/New/"},
        )
        self.assertIn(code, (201, 204))
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="Old",
                deleted_at__isnull=True,
            ).exists()
        )
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="New",
                node_type=File.NodeType.FOLDER,
                deleted_at__isnull=True,
            ).exists()
        )

    def test_move_file_subfolder_to_root(self):
        """MOVE a file from a subfolder back to the root collection."""
        sub = tree.create_folder(self.user, "Sub")
        tree.create_file(
            self.user,
            "x.txt",
            parent=sub,
            content=ContentFile(b"x", name="x.txt"),
            mime_type="text/plain",
        )
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/Sub/x.txt",
            headers={"Destination": f"{DAV_HOME}/x.txt"},
        )
        self.assertIn(code, (201, 204))
        moved = File.objects.get(
            owner=self.user,
            name="x.txt",
            deleted_at__isnull=True,
        )
        self.assertIsNone(moved.parent)
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="x.txt",
                parent=sub,
                deleted_at__isnull=True,
            ).exists()
        )

    def test_move_file_between_sibling_folders(self):
        """MOVE a file from one folder to a sibling folder."""
        a = tree.create_folder(self.user, "A")
        b = tree.create_folder(self.user, "B")
        tree.create_file(
            self.user,
            "doc.txt",
            parent=a,
            content=ContentFile(b"d", name="doc.txt"),
            mime_type="text/plain",
        )
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/A/doc.txt",
            headers={"Destination": f"{DAV_HOME}/B/doc.txt"},
        )
        self.assertIn(code, (201, 204))
        moved = File.objects.get(
            owner=self.user,
            name="doc.txt",
            deleted_at__isnull=True,
        )
        self.assertEqual(moved.parent, b)
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="doc.txt",
                parent=a,
                deleted_at__isnull=True,
            ).exists()
        )

    def test_move_file_with_rename_to_other_folder(self):
        """MOVE that combines a parent change and a name change."""
        a = tree.create_folder(self.user, "A")
        b = tree.create_folder(self.user, "B")
        tree.create_file(
            self.user,
            "old.txt",
            parent=a,
            content=ContentFile(b"x", name="old.txt"),
            mime_type="text/plain",
        )
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/A/old.txt",
            headers={"Destination": f"{DAV_HOME}/B/new.txt"},
        )
        self.assertIn(code, (201, 204))
        moved = File.objects.get(
            owner=self.user,
            name="new.txt",
            parent=b,
            deleted_at__isnull=True,
        )
        self.assertEqual(moved.size, 1)
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="old.txt",
                parent=a,
                deleted_at__isnull=True,
            ).exists()
        )

    def test_move_overwrite_default_replaces_destination(self):
        """MOVE without ``Overwrite`` header defaults to overwrite (RFC 4918 §10.6)."""
        tree.create_file(
            self.user,
            "src.txt",
            content=ContentFile(b"new", name="src.txt"),
            mime_type="text/plain",
        )
        tree.create_file(
            self.user,
            "dest.txt",
            content=ContentFile(b"old", name="dest.txt"),
            mime_type="text/plain",
        )
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/src.txt",
            headers={"Destination": f"{DAV_HOME}/dest.txt"},
        )
        self.assertIn(code, (201, 204))
        # Source is gone, only one dest.txt remains and it has the new bytes.
        self.assertFalse(
            File.objects.filter(
                owner=self.user,
                name="src.txt",
                deleted_at__isnull=True,
            ).exists()
        )
        live = File.objects.filter(
            owner=self.user,
            name="dest.txt",
            deleted_at__isnull=True,
        )
        self.assertEqual(live.count(), 1)

    def test_move_overwrite_false_with_existing_destination_returns_412(self):
        """MOVE with ``Overwrite: F`` to an existing target must return 412 (RFC 4918 §10.6)."""
        tree.create_file(
            self.user,
            "src.txt",
            content=ContentFile(b"a", name="src.txt"),
            mime_type="text/plain",
        )
        tree.create_file(
            self.user,
            "dest.txt",
            content=ContentFile(b"b", name="dest.txt"),
            mime_type="text/plain",
        )
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/src.txt",
            headers={
                "Destination": f"{DAV_HOME}/dest.txt",
                "Overwrite": "F",
            },
        )
        self.assertEqual(code, 412)
        # Both files must still exist, untouched.
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="src.txt",
                deleted_at__isnull=True,
            ).exists()
        )
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="dest.txt",
                deleted_at__isnull=True,
            ).exists()
        )

    # ── COPY ──

    def test_copy_file(self):
        content = ContentFile(b"copy me", name="orig.txt")
        tree.create_file(self.user, "orig.txt", content=content, mime_type="text/plain")
        code, _, _ = self._request(
            "COPY",
            f"{HOME}/orig.txt",
            headers={"Destination": f"{DAV_HOME}/dup.txt"},
        )
        self.assertIn(code, (201, 204))
        # Both should exist
        self.assertTrue(
            File.objects.filter(
                owner=self.user,
                name="orig.txt",
                deleted_at__isnull=True,
            ).exists()
        )
        dup = File.objects.get(
            owner=self.user,
            name="dup.txt",
            deleted_at__isnull=True,
        )
        dup.content.open("rb")
        self.assertEqual(dup.content.read(), b"copy me")
        dup.content.close()

    def test_copy_folder_does_not_duplicate_children_at_root(self):
        """COPY of a folder must reproduce the tree at the destination and
        nowhere else. WsgiDAV calls copy_move_single on the collection AND
        on each descendant (with a '/dst//child' destination), which used
        to leave stray copies of every child at the root."""
        self._request("MKCOL", f"{HOME}/src")
        self._request("PUT", f"{HOME}/src/a.txt", body=b"alpha")
        self._request("PUT", f"{HOME}/src/b.txt", body=b"beta")

        code, _, _ = self._request(
            "COPY",
            f"{HOME}/src",
            headers={
                "Destination": f"{DAV_HOME}/dst",
                "Depth": "infinity",
            },
        )
        self.assertIn(code, (201, 204))

        paths = sorted(
            File.objects.filter(owner=self.user, deleted_at__isnull=True).values_list(
                "path", flat=True
            )
        )
        self.assertEqual(
            paths,
            ["dst", "dst/a.txt", "dst/b.txt", "src", "src/a.txt", "src/b.txt"],
        )
        code, _, body = self._request("GET", f"{HOME}/dst/a.txt")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"alpha")

    def test_interrupted_overwrite_put_preserves_content(self):
        """A PUT that dies mid-transfer (fewer bytes than Content-Length)
        must be rejected AND leave the previous content readable."""
        code, _, _ = self._request("PUT", f"{HOME}/doc.txt", body=b"original payload")
        self.assertIn(code, (201, 204))

        code, _, _ = self._request(
            "PUT", f"{HOME}/doc.txt", body=b"x" * 10, content_length="100"
        )
        self.assertEqual(code, 400)

        code, _, body = self._request("GET", f"{HOME}/doc.txt")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"original payload")

    # ── GET nonexistent ──

    def test_get_nonexistent_returns_404(self):
        code, _, _ = self._request("GET", f"{HOME}/nope.txt")
        self.assertEqual(code, 404)

    # ── user isolation ──

    def test_cannot_see_other_users_files(self):
        other = User.objects.create_user(
            username="other2", email="o2@test.com", password="p"
        )
        tree.create_file(other, "secret.txt", mime_type="text/plain")
        for folder in (HOME, f"/{GROUPS}", f"/{SHARED}"):
            with self.subTest(folder=folder):
                code, _, body = self._request(
                    "PROPFIND", folder, headers={"Depth": "1"}
                )
                self.assertEqual(code, 207)
                self.assertNotIn(b"secret.txt", body)

    # ── app lock ──

    def _hold_lock(self, file_obj, user, *, expires_in=timedelta(minutes=5)):
        """Put the in-app editor's lock on *file_obj* for *user*."""
        now = timezone.now()
        File.objects.filter(pk=file_obj.pk).update(
            locked_by=user,
            locked_at=now,
            lock_expires_at=now + expires_in,
        )

    def _locked_by_someone_else(self, name="held.txt", body=b"editor buffer"):
        """A file this session can reach, locked by another user.

        Refreshed before it is handed back: ``_hold_lock`` writes through a
        queryset, which leaves the in-memory instance believing it is unlocked
        - a caller reading ``file_obj.locked_by`` off a stale copy would get
        None and quietly test nothing.
        """
        other = User.objects.create_user(
            username="davholder", email="hold@test.com", password="p"
        )
        file_obj = tree.create_file(
            self.user,
            name,
            content=ContentFile(body, name=name),
            mime_type="text/plain",
        )
        self._hold_lock(file_obj, other)
        file_obj.refresh_from_db()
        return file_obj

    def test_put_refused_while_another_user_holds_the_app_lock(self):
        """The whole point: a mounted client must not overwrite an open note."""
        file_obj = self._locked_by_someone_else()
        code, _, _ = self._request("PUT", f"{HOME}/held.txt", body=b"clobbered")
        self.assertEqual(code, 423)
        code, _, body = self._request("GET", f"{HOME}/held.txt")
        self.assertEqual(body, b"editor buffer")
        file_obj.refresh_from_db()
        self.assertEqual(file_obj.size, len(b"editor buffer"))

    def test_put_allowed_once_the_app_lock_expired(self):
        file_obj = self._locked_by_someone_else(name="stale.txt")
        self._hold_lock(file_obj, file_obj.locked_by, expires_in=-timedelta(seconds=1))
        # The write has to get through an expired lock, not through no lock:
        # without a holder on the row this asserts nothing at all.
        file_obj.refresh_from_db()
        self.assertIsNotNone(file_obj.locked_by_id)

        code, _, _ = self._request("PUT", f"{HOME}/stale.txt", body=b"fresh")
        self.assertIn(code, (201, 204))
        code, _, body = self._request("GET", f"{HOME}/stale.txt")
        self.assertEqual(body, b"fresh")

    def test_put_allowed_for_the_lock_holder(self):
        file_obj = tree.create_file(
            self.user,
            "mine.txt",
            content=ContentFile(b"old", name="mine.txt"),
            mime_type="text/plain",
        )
        self._hold_lock(file_obj, self.user)
        code, _, _ = self._request("PUT", f"{HOME}/mine.txt", body=b"new")
        self.assertIn(code, (201, 204))

    def test_delete_refused_while_another_user_holds_the_app_lock(self):
        file_obj = self._locked_by_someone_else(name="keep.txt")
        code, _, _ = self._request("DELETE", f"{HOME}/keep.txt")
        self.assertEqual(code, 423)
        file_obj.refresh_from_db()
        self.assertIsNone(file_obj.deleted_at)

    def test_move_refused_while_another_user_holds_the_app_lock(self):
        file_obj = self._locked_by_someone_else(name="pinned.txt")
        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/pinned.txt",
            headers={"Destination": f"{DAV_HOME}/moved.txt"},
        )
        self.assertEqual(code, 423)
        file_obj.refresh_from_db()
        self.assertEqual(file_obj.name, "pinned.txt")

    def test_dav_lock_refused_while_another_user_holds_the_app_lock(self):
        self._locked_by_someone_else(name="taken.txt")
        code, _, _ = self._request(
            "LOCK",
            f"{HOME}/taken.txt",
            body=_LOCK_BODY,
            headers={"Content-Type": "application/xml", "Timeout": "Second-180"},
        )
        self.assertGreaterEqual(code, 400)

    def test_dav_lock_takes_the_app_lock(self):
        """A DAV lock is the same lock the browser editor reads."""
        file_obj = tree.create_file(self.user, "word.docx", mime_type="text/plain")
        code, headers, _ = self._request(
            "LOCK",
            f"{HOME}/word.docx",
            body=_LOCK_BODY,
            headers={"Content-Type": "application/xml", "Timeout": "Second-180"},
        )
        self.assertIn(code, (200, 201))
        file_obj.refresh_from_db()
        self.assertEqual(file_obj.locked_by_id, self.user.pk)
        # RFC 4918 sends the token as a Coded-URL; the row stores the bare token.
        self.assertTrue(file_obj.lock_token)
        self.assertEqual(headers.get("Lock-Token"), f"<{file_obj.lock_token}>")
        self.assertTrue(file_obj.is_locked())

    def test_dav_unlock_releases_the_app_lock(self):
        file_obj = tree.create_file(self.user, "word2.docx", mime_type="text/plain")
        _, headers, _ = self._request(
            "LOCK",
            f"{HOME}/word2.docx",
            body=_LOCK_BODY,
            headers={"Content-Type": "application/xml", "Timeout": "Second-180"},
        )
        file_obj.refresh_from_db()
        self.assertTrue(file_obj.is_locked())

        code, _, _ = self._request(
            "UNLOCK",
            f"{HOME}/word2.docx",
            headers={"Lock-Token": headers["Lock-Token"]},
        )
        self.assertEqual(code, 204)
        file_obj.refresh_from_db()
        self.assertIsNone(file_obj.locked_by_id)
        self.assertEqual(file_obj.lock_token, "")
        self.assertFalse(file_obj.is_locked())

    # ── saving through a rename ──

    def _save_by_rename(self, name, body, temp_name=None):
        """Save *name* the way davfs2, gedit and LibreOffice do: write a temp
        file next to it, then MOVE it over the original."""
        temp_name = temp_name or f".{name}.tmp"
        self._request("PUT", f"{HOME}/{temp_name}", body=body)
        return self._request(
            "MOVE",
            f"{HOME}/{temp_name}",
            headers={"Destination": f"{DAV_HOME}/{name}", "Overwrite": "T"},
        )

    def _advertised_used_bytes(self):
        _, _, body = self._request(
            "PROPFIND",
            "/",
            body=(
                b'<?xml version="1.0"?><propfind xmlns="DAV:"><prop>'
                b"<quota-used-bytes/></prop></propfind>"
            ),
            headers={"Depth": "0", "Content-Type": "application/xml"},
        )
        return int(body.split(b"quota-used-bytes>")[1].split(b"<")[0])

    def test_move_over_a_file_replaces_its_content_in_place(self):
        dest = tree.create_file(
            self.user,
            "report.odt",
            content=ContentFile(b"old", name="report.odt"),
            mime_type="application/vnd.oasis.opendocument.text",
        )
        FileFavorite.objects.create(owner=self.user, file=dest)

        code, _, _ = self._save_by_rename("report.odt", b"new version")

        self.assertEqual(code, 204)
        dest.refresh_from_db()
        self.assertIsNone(dest.deleted_at)
        self.assertEqual(dest.size, len(b"new version"))
        with dest.content.open("rb") as f:
            self.assertEqual(f.read(), b"new version")
        # Same row: what hangs off the document survives the save.
        self.assertTrue(FileFavorite.objects.filter(file=dest).exists())
        # The temp file is gone for good, not parked in the trash.
        self.assertEqual(File.objects.filter(owner=self.user).count(), 1)
        _, names = dest.content.storage.listdir(posixpath.dirname(dest.content.name))
        self.assertFalse([n for n in names if n.endswith(".bak")])

    def test_saves_by_rename_do_not_grow_the_quota(self):
        body = b"x" * 1000
        self._request("PUT", f"{HOME}/report.odt", body=body)
        for _ in range(5):
            self._save_by_rename("report.odt", body)

        self.assertEqual(quota.personal_usage(self.user), len(body))
        self.assertEqual(self._advertised_used_bytes(), len(body))

    def test_move_over_a_file_locked_by_someone_else_is_refused(self):
        dest = self._locked_by_someone_else(name="held.odt")

        code, _, _ = self._save_by_rename("held.odt", b"clobbered")

        self.assertEqual(code, 423)
        dest.refresh_from_db()
        self.assertIsNone(dest.deleted_at)
        with dest.content.open("rb") as f:
            self.assertEqual(f.read(), b"editor buffer")
        self.assertTrue(
            File.objects.filter(name=".held.odt.tmp", deleted_at__isnull=True).exists()
        )

    def test_move_over_a_file_in_a_full_bucket_answers_507(self):
        group = Group.objects.create(name="Design")
        self.user.groups.add(group)
        tree.create_folder(self.user, "Design", group=group)
        self._request("PUT", f"/{GROUPS}/Design/logo.svg", body=b"tiny")
        GroupStorageQuota.objects.create(group=group, quota_bytes=10)
        self._request("PUT", f"{HOME}/logo.svg", body=b"far too big for the group")

        code, _, _ = self._request(
            "MOVE",
            f"{HOME}/logo.svg",
            headers={"Destination": f"{DAV}/{GROUPS}/Design/logo.svg"},
        )

        self.assertEqual(code, 507)
        code, _, body = self._request("GET", f"/{GROUPS}/Design/logo.svg")
        self.assertEqual(body, b"tiny")
        code, _, body = self._request("GET", f"{HOME}/logo.svg")
        self.assertEqual(body, b"far too big for the group")

    def _shared_with_me(self, name, body):
        """A root file another user owns and shared read-only with this one."""
        owner = User.objects.create_user(
            username="davsharer", email="sharer@test.com", password="p"
        )
        file_obj = tree.create_file(
            owner, name, content=ContentFile(body, name=name), mime_type="text/plain"
        )
        FileShare.objects.create(
            file=file_obj,
            shared_by=owner,
            shared_with=self.user,
            permission=FileShare.Permission.READ_ONLY,
        )
        return file_obj

    def test_moving_someone_elses_file_over_mine_never_destroys_it(self):
        shared = self._shared_with_me("theirs.txt", b"theirs")
        self._request("PUT", f"{HOME}/mine.txt", body=b"mine")

        self._request(
            "MOVE",
            f"/{SHARED}/theirs.txt",
            headers={"Destination": f"{DAV_HOME}/mine.txt"},
        )

        self.assertTrue(File.objects.filter(pk=shared.pk).exists())

    def test_an_unlimited_user_gets_a_free_space_figure_in_every_folder(self):
        """Without one the Windows redirector reports the local system drive."""
        UserStorageQuota.objects.create(user=self.user, quota_bytes=None)
        self._request("MKCOL", f"{HOME}/Docs/")
        for path in ("/", HOME, f"/{GROUPS}", f"/{SHARED}", f"{HOME}/Docs/"):
            _, _, body = self._request(
                "PROPFIND",
                path,
                body=(
                    b'<?xml version="1.0"?><propfind xmlns="DAV:"><prop>'
                    b"<quota-available-bytes/></prop></propfind>"
                ),
                headers={"Depth": "0", "Content-Type": "application/xml"},
            )
            self.assertRegex(body, rb"quota-available-bytes>\d+<", path)

    def test_a_failed_save_by_rename_leaves_both_files_as_they_were(self):
        self._request("PUT", f"{HOME}/report.odt", body=b"old")
        self._request("PUT", f"{HOME}/.report.odt.tmp", body=b"new version")
        dest = File.objects.get(owner=self.user, name="report.odt")
        temp = File.objects.get(owner=self.user, name=".report.odt.tmp")

        with patch(
            "workspace.files.services.content_writes.delete_for_good",
            side_effect=OSError("disk"),
        ):
            code, _, _ = self._request(
                "MOVE",
                f"{HOME}/.report.odt.tmp",
                headers={"Destination": f"{DAV_HOME}/report.odt"},
            )

        self.assertGreaterEqual(code, 400)
        for row, body in ((dest, b"old"), (temp, b"new version")):
            row.refresh_from_db()
            self.assertEqual(row.size, len(body))
            with row.content.open("rb") as f:
                self.assertEqual(f.read(), body)
        _, names = dest.content.storage.listdir(posixpath.dirname(dest.content.name))
        self.assertFalse([n for n in names if n.endswith(".bak")])
