"""DAV resource classes wrapping the File model."""

import errno
import functools
import io
import logging
import time
from contextlib import contextmanager
from urllib.parse import quote

from django.core.files.base import File as DjangoFile
from django.db import transaction
from wsgidav.dav_error import (
    HTTP_BAD_REQUEST,
    HTTP_CONFLICT,
    HTTP_CREATED,
    HTTP_FORBIDDEN,
    HTTP_INSUFFICIENT_STORAGE,
    HTTP_LOCKED,
    HTTP_PRECONDITION_FAILED,
    DAVError,
)
from wsgidav.dav_provider import DAVCollection, DAVNonCollection

from workspace.common.logging import scrub
from workspace.files.models import (
    File,
    canonical_name,
    files_storage,
)
from workspace.files.queries import FilePermission, can_create_in, get_permission
from workspace.files.services import detection, quota, tree
from workspace.files.services.content_hash import new_hasher
from workspace.files.services.content_writes import replace_content_storage
from workspace.files.services.hard_delete import delete_for_good
from workspace.files.services.locking import (
    LockConflict,
    Relocated,
    StaleContent,
    conflicting_lock,
)
from workspace.files.services.names import check_name_available
from workspace.files.services.refusals import Refusal, Refused, refusals
from workspace.files.services.transfers import (
    OnConflict,
    copy_in_place_of,
    copy_item,
    move_in_place_of,
    move_item,
)
from workspace.files.services.trash import trash_item
from workspace.files.storage_layout import live_path, write_key

from . import namespace

logger = logging.getLogger(__name__)


def _require_permission(user, file_obj, level, verb):
    """Raise 403 unless *user* holds *level* on *file_obj*.

    The levels are the REST API's: replacing a file's content needs WRITE (a
    read-write share), creating, renaming, moving or deleting needs EDIT.
    ``None`` stands for the root of the user's personal tree.
    """
    if file_obj is None:
        return
    permission = get_permission(user, file_obj)
    if permission is None or permission < level:
        raise DAVError(HTTP_FORBIDDEN, f"{verb} is not allowed here")


# How a refusal of the file services reads to a WebDAV client; anything else is
# a 403.
_DAV_STATUS = {
    Refusal.LOCKED: HTTP_LOCKED,
    Refusal.QUOTA: HTTP_INSUFFICIENT_STORAGE,
    Refusal.NAME_TAKEN: HTTP_PRECONDITION_FAILED,
    Refusal.STALE: HTTP_PRECONDITION_FAILED,
}


@contextmanager
def _dav_refusals(verb):
    """Answer a refused move, copy or delete the way a WebDAV client expects."""
    try:
        yield
    except Refused as refusal:
        if refusal.reason == Refusal.LOCKED:
            holder = getattr(refusal.holder, "username", "another user")
            message = f"File is locked by {holder}"
        elif refusal.reason == Refusal.QUOTA:
            message = str(refusal.__cause__)
        else:
            message = f"{verb} is not allowed here"
        raise DAVError(
            _DAV_STATUS.get(refusal.reason, HTTP_FORBIDDEN), message
        ) from refusal


def _refuse_overlong_names(method):
    """Answer a name the storage cannot hold with a 400, not a server error."""

    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise
            raise DAVError(HTTP_BAD_REQUEST, "Name too long to be stored.") from exc

    return wrapper


# How much of a PUT's start is kept to tell text from binary.
_HEAD_BYTES = 64 * 1024


class _StreamingWriteBuffer:
    """Write buffer that streams data straight into a staged storage write.

    Instead of buffering the entire file in ``/tmp`` via
    ``SpooledTemporaryFile``, this hands chunks to the storage as they
    arrive.  A small in-memory buffer accumulates data before each flush so
    the storage backend receives large sequential writes instead of many
    tiny ones.

    Because flushes block on the storage I/O, TCP backpressure propagates
    naturally: slow storage → slow ``write()`` → slow ``wsgi.input.read()``
    → TCP window shrinks → client slows down.  The result is a smooth
    progress bar on the client instead of "fast upload then stuck".

    The bytes only replace the current blob on ``finalize()``, which commits
    the staged write: an interrupted or refused PUT leaves the previous
    content where it was.
    """

    def __init__(self, writer, flush_size, max_bytes=None):
        self._writer = writer
        self._flush_size = flush_size
        self._max_bytes = max_bytes
        self._membuf = bytearray()
        self._total_size = 0
        self._hasher = new_hasher()
        # The start of the file, kept to tell text from binary once it is in.
        self._head = bytearray()

    def write(self, data):
        # Per chunk, not at the end: this buffer writes straight to storage, so
        # a client ignoring the advertised quota would fill the volume first.
        # wsgidav answers the DAVError with end_write(with_errors=True), which
        # aborts and cleans up, then a 507.
        if (
            self._max_bytes is not None
            and self._total_size + len(data) > self._max_bytes
        ):
            raise DAVError(HTTP_INSUFFICIENT_STORAGE, "Storage quota exceeded")
        self._membuf.extend(data)
        if len(self._head) < _HEAD_BYTES:
            self._head.extend(data[: _HEAD_BYTES - len(self._head)])
        self._total_size += len(data)
        self._hasher.update(data)
        if len(self._membuf) >= self._flush_size:
            self._flush()
        return len(data)

    def writelines(self, lines):
        for chunk in lines:
            self.write(chunk)

    def close(self):
        pass  # deferred - wsgidav calls close() before end_write()

    def _flush(self):
        if not self._membuf:
            return
        self._writer.write(self._membuf)
        self._membuf = bytearray()

    @property
    def size(self):
        return self._total_size

    @property
    def content_hash(self):
        return self._hasher.hexdigest()

    def reads_as_text(self):
        """Whether the bytes are text, read from their start; None for none,
        and for a detection that failed: the name alone decides then."""
        if not self._head:
            return None
        try:
            detected = detection.detect_from_stream(io.BytesIO(bytes(self._head)))
        except Exception:
            logger.warning(
                "Content detection failed for a WebDAV upload", exc_info=True
            )
            return None
        return detection.reads_as_text(detected.label)

    def finalize(self):
        """Flush remaining data and publish the blob in one step.

        On failure the staged bytes are dropped: wsgidav calls end_write once,
        and nothing else would remove them - a ``.part`` file the sync would
        adopt as the user's, or a multipart upload left open in the bucket.
        """
        try:
            self._flush()
            self._writer.commit()
        except BaseException:
            self._writer.abort()
            raise

    def abort(self):
        """Drop the staged bytes; the previous content (if any) survives."""
        self._writer.abort()


class _LockKeyed:
    """Files the resource's locks under a key of its own (``namespace.lock_key``),
    not under an address it shares with every other user's resource."""

    def get_ref_url(self):
        return self._lock_url(self.get_preferred_path())

    def _lock_url(self, path):
        return quote(namespace.lock_key(self._user, path))

    @property
    def _lock_manager(self):
        return getattr(self.provider, "lock_manager", None)

    def _drop_locks(self, path):
        """Remove the locks on *path* and below it: what they were on left."""
        if self._lock_manager is not None:
            self._lock_manager.remove_all_locks_from_url(
                self._lock_url(path), recursive=True
            )


class _TreeNode(_LockKeyed):
    """What deleting, moving and copying a node of a tree does.

    wsgidav's own MOVE and COPY delete what is at the destination before
    anything is known to be allowed there, then transfer one resource at a
    time, each of which can fail. So neither gets to run: ``handle_move`` and
    ``handle_copy`` answer every request, and the services behind them put a
    whole tree in place or refuse with nothing changed.
    """

    def delete(self):
        with _dav_refusals("DELETE"):
            trash_item(self._user, self._file)
        self._drop_locks(self.path)

    @_refuse_overlong_names
    def handle_move(self, dest_path):
        target = self._node_at(dest_path)
        with _dav_refusals("MOVE"):
            if target is None or target.pk == self._file.pk:
                # The name in its other Unicode form names the same node:
                # composed already, it stays as it is.
                parent, name = _destination(self._user, dest_path, "MOVE")
                move_item(self._user, self._file, parent, OnConflict.ERROR, name=name)
            else:
                result = move_in_place_of(self._user, self._file, target)
                self._drop_locks_of_replaced(dest_path, target, result)
        if target is None or target.pk != self._file.pk:
            self._drop_locks(self.path)
        return self._answer(created=target is None)

    @_refuse_overlong_names
    def handle_copy(self, dest_path, *, depth_infinity):
        # A file has no members to leave out, whatever the depth says.
        with_members = depth_infinity or self._file.is_file()
        target = self._node_at(dest_path)
        left_out = ()
        with _dav_refusals("COPY"), refusals():
            if target is not None:
                result = copy_in_place_of(
                    self._user, self._file, target, with_members=with_members
                )
                self._drop_locks_of_replaced(dest_path, target, result)
                left_out = result.left_out
            else:
                parent, name = _destination(self._user, dest_path, "COPY")
                # Held in another case, or it would have been the target.
                check_name_available(self._user, parent, name, self._file.node_type)
                if with_members:
                    left_out = copy_item(
                        self._user, self._file, parent, OnConflict.ERROR, name=name
                    ).left_out
                else:
                    _require_permission(self._user, parent, FilePermission.EDIT, "COPY")
                    tree.create_folder(
                        self._user, name, parent=parent, acting_user=self._user
                    )
        return self._answer(created=target is None, left_out=left_out)

    def _node_at(self, dest_path):
        return namespace.node_at(self._user, _dest_parts(dest_path))

    def _drop_locks_of_replaced(self, dest_path, target, result):
        """A node that only changed content keeps its lock; one that went to
        the trash leaves its address, and the lock with it."""
        if result.node.pk != target.pk:
            self._drop_locks(dest_path)

    def _answer(self, *, created, left_out=()):
        """What wsgidav reports: True is its 204, and one entry on the
        resource itself is the status of the whole request."""
        if left_out:
            refused = DAVError(HTTP_FORBIDDEN, "File is quarantined")
            return [(self._href_of(node), refused) for node in left_out]
        if created:
            return [(self.get_href(), DAVError(HTTP_CREATED))]
        return True

    def _href_of(self, node):
        """The href of a *node* somewhere below this one."""
        names = []
        while node is not None and node.pk != self._file.pk:
            names.append(node.name)
            node = node.parent
        path = "/".join([self.path.rstrip("/"), *reversed(names)])
        return FileResource(path, self.environ, node).get_href()


class _Collection(_LockKeyed, DAVCollection):
    """What every collection does with its members; a subclass says which
    they are, as ``(name, resource)`` pairs."""

    def __init__(self, path, environ):
        super().__init__(path, environ)
        self._user = environ["workspace.user"]

    def get_display_info(self):
        return {"type": "Directory"}

    def _entries(self):
        raise NotImplementedError

    def _listing(self):
        if not hasattr(self, "_listing_cache"):
            self._listing_cache = list(self._entries())
        return self._listing_cache

    def _child_path(self, name):
        return self.path.rstrip("/") + "/" + name

    def get_member_names(self):
        return [name for name, _ in self._listing()]

    def get_member(self, name):
        asked = canonical_name(name)
        return next(
            (
                resource
                for listed, resource in self._listing()
                if canonical_name(listed) == asked
            ),
            None,
        )

    def get_member_list(self):
        return [resource for _, resource in self._listing()]


class _TreeFolder:
    """The members of a folder of a tree, and what is created in it.

    ``_file`` is the folder, None for the root of the user's personal tree.
    """

    _file = None

    def _entries(self):
        for node in namespace.members(self._user, self._file):
            yield node.name, self._wrap(node)

    def _wrap(self, file_obj):
        child_path = self._child_path(file_obj.name)
        if file_obj.is_folder():
            return FolderResource(child_path, self.environ, file_obj)
        return FileResource(child_path, self.environ, file_obj)

    @_refuse_overlong_names
    def create_empty_resource(self, name):
        # Reuse an existing file to avoid duplicates from concurrent PUTs
        # (e.g. Windows retries while a slow upload is still in progress):
        # the one any member created, in a group folder.
        file_obj = namespace.named(namespace.members(self._user, self._file), name)
        if file_obj is None or not file_obj.is_file():
            _require_permission(self._user, self._file, FilePermission.EDIT, "PUT")
            self._refuse_new_member_under_a_lock(name)
            file_obj = tree.create_file(
                self._user,
                name,
                parent=self._file,
                acting_user=self._user,
            )
            return FileResource(
                self._child_path(name), self.environ, file_obj, created=True
            )
        return FileResource(self._child_path(name), self.environ, file_obj)

    def _refuse_new_member_under_a_lock(self, name):
        """Raise 423 when a lock covers the new member *name*: one on this
        folder, above it, or left on the name by a file that is gone.

        wsgidav creates the file first and asks after, for a LOCK on a name
        nothing holds and for the name itself on a PUT: refused, the file
        would stay in the folder the refusal was protecting.
        """
        if self._lock_manager is None:
            return
        for url in (self.get_ref_url(), self._lock_url(self._child_path(name))):
            self._lock_manager.check_write_permission(
                url=url,
                depth="0",
                token_list=self.environ.get("wsgidav.ifLockTokenList", []),
                principal=self.environ.get("wsgidav.user_name"),
            )

    @_refuse_overlong_names
    def create_collection(self, name):
        _require_permission(self._user, self._file, FilePermission.EDIT, "MKCOL")
        tree.create_folder(
            self._user,
            name,
            parent=self._file,
            acting_user=self._user,
        )
        return True

    def _group_id(self):
        return self._file.group_id if self._file is not None else None

    def get_used_bytes(self):
        return _advertised_space(self.environ, self._user, self._group_id())[0]

    def get_available_bytes(self):
        return _advertised_space(self.environ, self._user, self._group_id())[1]


class _LayoutCollection(_Collection):
    """A folder of the layout itself: the root and the three it lists.

    It is listed and entered. Nothing deletes, moves or copies it, whatever
    it holds, and nothing is created in it unless a subclass says where that
    would go.
    """

    def _refuse(self, verb):
        raise DAVError(HTTP_FORBIDDEN, f"{verb} is not allowed here")

    def get_creation_date(self):
        # davfs2 marks the directory cache invalid when the parent
        # collection lacks ``creationdate`` / ``getlastmodified`` -
        # readdir then returns EINVAL and open(O_CREAT) returns EIO.
        # Use the user's join date: stable, never zero, no extra query.
        return self._user.date_joined.timestamp()

    def get_last_modified(self):
        return self._user.date_joined.timestamp()

    def create_empty_resource(self, name):
        self._refuse("PUT")

    def create_collection(self, name):
        self._refuse("MKCOL")

    def handle_delete(self):
        # Before wsgidav walks the members: left to it, a DELETE here would
        # trash every one of them and only then fail on the folder itself.
        self._refuse("DELETE")

    def delete(self):
        self._refuse("DELETE")

    def handle_move(self, dest_path):
        self._refuse("MOVE")

    def handle_copy(self, dest_path, *, depth_infinity):
        self._refuse("COPY")

    def get_used_bytes(self):
        return None

    def get_available_bytes(self):
        # A client that gets no figure makes up its own (see
        # ``_advertised_space``); a write that does land here replaces a
        # shared file, in its owner's bucket.
        return _disk_free_bytes()


class RootCollection(_LayoutCollection):
    """The root of the mount: the three trees, and nothing else."""

    def _entries(self):
        for name, collection in _TOP_LEVEL.items():
            yield name, collection(self._child_path(name), self.environ)

    def get_display_name(self):
        # WsgiDAV defaults to the URL basename, which is empty for the
        # root collection - Windows Mini-Redirector then shows a blank
        # entry in Explorer.  A static label avoids that.
        return "workspace"

    # What Windows reports as the mounted drive's free space.
    def get_used_bytes(self):
        return _advertised_space(self.environ, self._user, None)[0]

    def get_available_bytes(self):
        return _advertised_space(self.environ, self._user, None)[1]


class PersonalCollection(_TreeFolder, _LayoutCollection):
    """``/My Files``: the root of the user's personal tree."""


class GroupsCollection(_LayoutCollection):
    """``/Groups``: the root folders of the groups the user is in."""

    def _entries(self):
        for folder in namespace.group_roots(self._user):
            path = self._child_path(folder.name)
            yield folder.name, FolderResource(path, self.environ, folder)


class SharedCollection(_LayoutCollection):
    """``/Shared``: the files shared with the user, in one flat folder."""

    def _entries(self):
        for name, file_obj in namespace.shared_listing(self._user).items():
            yield name, FileResource(self._child_path(name), self.environ, file_obj)


_TOP_LEVEL = {
    namespace.PERSONAL: PersonalCollection,
    namespace.GROUPS: GroupsCollection,
    namespace.SHARED: SharedCollection,
}


def top_level_collection(name, path, environ):
    """The collection ``/<name>`` is, or None."""
    collection = _TOP_LEVEL.get(name)
    return collection(path, environ) if collection is not None else None


class FolderResource(_TreeFolder, _TreeNode, _Collection):
    """Wraps a ``File(node_type=FOLDER)`` instance."""

    def __init__(self, path, environ, file_obj):
        super().__init__(path, environ)
        self._file = file_obj

    def get_creation_date(self):
        return self._file.created_at.timestamp()

    def get_last_modified(self):
        return self._file.updated_at.timestamp()

    def support_recursive_delete(self):
        return True


class FileResource(_TreeNode, DAVNonCollection):
    """Wraps a ``File(node_type=FILE)`` instance.

    ``created`` is for the empty file this very request made to write into.
    """

    def __init__(self, path, environ, file_obj, *, created=False):
        super().__init__(path, environ)
        self._file = file_obj
        self._user = environ["workspace.user"]
        self._created = created

    def get_content_length(self):
        return self._file.size or 0

    def get_content_type(self):
        return self._file.mime_type or "application/octet-stream"

    def get_creation_date(self):
        return self._file.created_at.timestamp()

    def get_last_modified(self):
        return self._file.updated_at.timestamp()

    def get_display_info(self):
        return {"type": self._file.type or "File"}

    def get_content(self):
        from workspace.files.services.scanning.policy import blocked_reason

        reason = blocked_reason(self._file)
        if reason is not None:
            logger.warning(
                "WebDAV GET refused for quarantined %s (%s)",
                scrub(self.path),
                scrub(reason),
            )
            raise DAVError(HTTP_FORBIDDEN, "File is quarantined")
        if not self._file.content:
            return io.BytesIO(b"")
        self._file.content.open("rb")
        return self._file.content

    def _refuse_if_locked(self, verb):
        """Raise 423 when someone else holds the app lock on this file.

        wsgidav keeps its own lock table, and until ``webdav/locks.py`` mirrors
        a DAV lock onto the File row the two tables describe the same file
        independently. A mounted client that never issues LOCK bypasses both,
        which is why the refusal sits on the write itself rather than on the
        LOCK method alone.
        """
        holder = conflicting_lock(self._file, self._user)
        if holder is None:
            return
        logger.info(
            "WebDAV %s refused for %s by %s: locked by %s",
            verb,
            scrub(self.path),
            scrub(getattr(self._user, "username", "?")),
            scrub(holder.username),
        )
        raise DAVError(HTTP_LOCKED, f"File is locked by {holder.username}")

    @_refuse_overlong_names
    def begin_write(self, content_type=None):
        _require_permission(self._user, self._file, FilePermission.WRITE, "PUT")
        self._refuse_if_locked("PUT")

        # An overwrite frees the bytes it replaces, so credit them back before
        # deciding how much room is left.
        remaining = quota.remaining_bytes(
            owner=self._file.owner_id, group=self._file.group_id
        )
        ceiling = None
        if remaining is not None:
            # The bytes already held are always writable again, even when an
            # administrator lowered the quota below current usage and left
            # `remaining` negative - a shrinking file must stay saveable.
            ceiling = (self._file.size or 0) + max(0, remaining)
            declared = int(self.environ.get("CONTENT_LENGTH") or 0)
            if declared > ceiling:
                raise DAVError(HTTP_INSUFFICIENT_STORAGE, "Storage quota exceeded")

        # A client that sent If-Match asked to be refused rather than to
        # overwrite a newer version; wsgidav has already checked it against the
        # ETag for this request. Carrying the version it matched into the write
        # is what makes the promise survive an upload that takes minutes - the
        # window an If-Match on its own leaves wide open.
        if_match = (self.environ.get("HTTP_IF_MATCH") or "").strip()
        self._expected_hash = (
            self._file.content_hash if if_match and if_match != "*" else None
        )

        # Where the file sits as the PUT begins, and the key its bytes are
        # staged for: its tree path where the layout mirrors the tree, a key
        # of its own otherwise.
        self._tree_path = live_path(self._file)
        self._storage_path = write_key(self._file)
        self._write_buf = _StreamingWriteBuffer(
            self._file.content.storage.staged_writer(self._storage_path),
            DjangoFile.DEFAULT_CHUNK_SIZE,
            max_bytes=ceiling,
        )
        self._write_started_at = time.monotonic()
        logger.info(
            "PUT started for %s by %s",
            scrub(self.path),
            scrub(getattr(self._user, "username", "?")),
        )
        return self._write_buf

    def _discard_placeholder(self):
        """Take back the empty file this request created, if still empty.

        One that was there before it stays, never written or not: a refused
        write changes nothing. Refreshed first, so a concurrent PUT that has
        populated it since survives.
        """
        if not self._created:
            return
        try:
            self._file.refresh_from_db()
        except File.DoesNotExist:
            return  # already gone
        if self._file.size is None:
            # Its creation was announced: so is this.
            delete_for_good(self._file, acting_user=self._user)

    def end_write(self, *, with_errors):
        # No buffer means begin_write refused the upload before opening one.
        # do_PUT still creates the empty row first, so the failure path must
        # run all the same.
        buf = getattr(self, "_write_buf", None)
        started_at = getattr(self, "_write_started_at", None)
        elapsed = 0.0 if started_at is None else time.monotonic() - started_at
        username = scrub(getattr(self._user, "username", "?"))

        if with_errors or buf is None:
            if buf is not None:
                buf.abort()
            logger.warning(
                "PUT failed for %s by %s (%.2fs)",
                scrub(self.path),
                username,
                elapsed,
            )
            self._discard_placeholder()
            return

        # Detect partial uploads: if the client announced Content-Length
        # but we received fewer bytes, the connection was dropped
        # mid-transfer (e.g. Windows timeout). Reject so we don't save
        # a corrupted file.
        expected = int(self.environ.get("CONTENT_LENGTH") or 0)
        if expected and buf.size != expected:
            buf.abort()
            logger.warning(
                "PUT rejected for %s by %s: incomplete transfer "
                "(%d of %d bytes, %.2fs)",
                scrub(self.path),
                username,
                buf.size,
                expected,
                elapsed,
            )
            self._discard_placeholder()
            raise DAVError(HTTP_BAD_REQUEST, "Incomplete upload")

        try:
            self._publish(buf, username)
        except Exception as exc:
            # The empty row do_PUT created for a new file stays behind a
            # failed upload unless it goes now, outside the transaction it
            # would have been rolled back with.
            self._discard_placeholder()
            if isinstance(exc, (LockConflict, StaleContent, Relocated)):
                self._refusal_error(exc, username)
            raise

        logger.info(
            "PUT completed for %s by %s (%d bytes, %.2fs)",
            scrub(self.path),
            username,
            buf.size,
            time.monotonic() - self._write_started_at,
        )

    def _publish(self, buf, username):
        """Point the row at the bytes received, and put them in place.

        The row goes first and the bytes follow: the blob still sits in its
        temp file, so a refused write leaves the previous content exactly
        where it was instead of having already replaced it.
        """
        # Read only where it decides something: a Magika pass per PUT costs.
        text = buf.reads_as_text() if detection.text_decides(self._file.name) else None
        with transaction.atomic():
            try:
                # The record may have been hard-deleted by a concurrent retry's
                # end_write(with_errors=True) during our (slow) upload.  If so,
                # recreate it so the file on disk is not orphaned.
                try:
                    self._file.refresh_from_db()
                except File.DoesNotExist:
                    parent = self._folder_to_recreate_in()
                    logger.warning(
                        "File record deleted during upload for %s by %s, recreating",
                        scrub(self.path),
                        username,
                    )
                    self._file = tree.create_file(
                        self._user,
                        self._file.name,
                        parent=parent,
                        acting_user=self._user,
                    )
                # The client wrote to the path the file had when the PUT
                # began. A rename, a move or a trip to the trash since leaves
                # another file there, or none - and, where the layout mirrors
                # the tree, has the blob somewhere else than the staged bytes.
                if (
                    self._file.deleted_at is not None
                    or live_path(self._file) != self._tree_path
                ):
                    raise Relocated()
                replace_content_storage(
                    self._file,
                    storage_path=self._storage_path,
                    size=buf.size,
                    content_hash=buf.content_hash,
                    acting_user=self._user,
                    expected_hash=getattr(self, "_expected_hash", None),
                    text=text,
                )
            except BaseException:
                buf.abort()
                raise
            # Flush the remaining buffer and move the blob into place.
            # Inside the transaction: a storage failure here has to take
            # the row that already points at it down with it.
            buf.finalize()

    def _folder_to_recreate_in(self):
        """The folder the vanished row sat in, None for the user's own root.

        Recreating is creating, which a share never allowed: it opened the
        file, not the folder around it. Raises ``Relocated`` where the user
        may not create, or where the folder went with the file.
        """
        if self._file.parent_id is None:
            if self._file.owner_id != self._user.id:
                raise Relocated()
            return None
        parent = File.objects.filter(pk=self._file.parent_id).first()
        if parent is None or not can_create_in(self._user, parent):
            raise Relocated()
        return parent

    def _refusal_error(self, exc, username):
        """Raise the DAV answer a refused content write owes the client."""
        logger.info(
            "PUT refused for %s by %s: %s",
            scrub(self.path),
            username,
            scrub(str(exc)),
        )
        if isinstance(exc, LockConflict):
            holder = getattr(exc.holder, "username", "another user")
            raise DAVError(HTTP_LOCKED, f"File is locked by {holder}") from exc
        if isinstance(exc, Relocated):
            raise DAVError(
                HTTP_CONFLICT, "The file was moved while it was being uploaded."
            ) from exc
        raise DAVError(
            HTTP_PRECONDITION_FAILED, "The file changed since it was loaded."
        ) from exc

    def support_content_length(self):
        return True

    def prevent_locking(self):
        """Refuse a DAV LOCK while another user holds the app lock.

        wsgidav answers 403 rather than the 423 a lock conflict deserves, but
        refusing is what matters: a client that took the DAV lock here would
        believe it owns a file the browser editor is holding. A user who may
        not write the file has no business locking others out of it either.
        """
        permission = get_permission(self._user, self._file)
        if permission is None or permission < FilePermission.WRITE:
            return True
        return conflicting_lock(self._file, self._user) is not None

    def support_etag(self):
        return True

    def get_etag(self):
        # WsgiDAV's contract (util.checked_etag): return the bare value
        # without quotes - wsgidav adds them when serializing the HTTP
        # ``ETag:`` header.  Returning a quoted string here triggers a
        # 500.
        return self._file.version_tag()


def _dest_parts(dest_path):
    """Split a WsgiDAV destination path into non-empty segments.

    WsgiDAV ends a collection's destination with a slash: unfiltered, its
    last segment would be empty and the name be taken for its parent.
    """
    return [part for part in dest_path.split("/") if part]


# What a store with no limit of its own advertises (object storage): every
# client takes a figure at face value, and one that gets none makes up its own.
_NO_LIMIT_FREE_BYTES = 2**50


def _disk_free_bytes():
    free = files_storage().free_bytes()
    return _NO_LIMIT_FREE_BYTES if free is None else free


def _advertised_space(environ, user, group_id):
    """``(used, available)`` for the bucket a write into a collection lands in.

    Every collection answers, an unlimited bucket included: a client that
    gets no {DAV:}quota-available-bytes makes up a figure of its own (the
    Windows redirector reports the local system drive) and refuses copies on
    it. A new file is charged to its folder's group, else to whoever writes
    it, so no other user's usage is ever disclosed. A group's figures stay
    with its members. ``available`` is capped by the disk: a quota the volume
    cannot hold is no promise.

    wsgidav asks both questions for every collection of a listing, twice on
    an allprop PROPFIND, so each bucket is resolved once per request.
    """
    cache = environ.setdefault("workspace.advertised_space", {})
    key = ("group", group_id) if group_id else ("user", user.pk)
    if key not in cache:
        if group_id and not user.groups.filter(pk=group_id).exists():
            cache[key] = (None, _disk_free_bytes())
            return cache[key]
        if group_id:
            used = quota.group_usage(group_id)
            limit = quota.effective_group_quota(group_id)
        else:
            used = quota.personal_usage(user)
            limit = quota.effective_quota(user)
        available = _disk_free_bytes()
        if limit is not None:
            remaining = max(0, limit - used)
            available = remaining if available is None else min(remaining, available)
        cache[key] = (used, available)
    return cache[key]


def _destination(user, dest_path, verb):
    """The folder *dest_path* sits in, and the name it has there."""
    *parent_parts, name = _dest_parts(dest_path) or [""]
    return _dest_parent(user, parent_parts, verb), name


def _dest_parent(user, parent_parts, verb):
    """The folder a MOVE or COPY destination sits in.

    None is the root of the user's personal tree. Nothing is put in the
    other folders of the layout (403), and a destination needs a folder to
    sit in (409): resolving neither to None would land the node in the
    user's personal root.
    """
    if parent_parts == [namespace.PERSONAL]:
        return None
    if len(parent_parts) < 2:
        raise DAVError(HTTP_FORBIDDEN, f"{verb} is not allowed here")
    parent = namespace.tree_node(user, parent_parts)
    if parent is None or not parent.is_folder():
        raise DAVError(HTTP_CONFLICT, "The destination folder does not exist.")
    return parent
