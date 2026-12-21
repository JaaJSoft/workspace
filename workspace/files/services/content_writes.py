"""Replacing a file's content.

Every content write is a conditional UPDATE that carries the lock predicate,
the file's being out of the trash, and the caller's expectation when there is
one: the statement that verifies the conditions is the one that invalidates
them, so two writers cannot both pass.

Where the layout mirrors the tree the bytes follow the row, never the other
way round, because a blob lives at the path its row derives and the storage
overwrites in place. Under the opaque layout the bytes go first, under a key
of their own: they replace nothing until the UPDATE names them, and the blob
that UPDATE stops naming is dropped once it commits.
"""

import codecs
import logging
import posixpath
import uuid

from django.core.files.base import File as DjangoFile
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from workspace.common.logging import scrub

from ..metrics import FILES_UPLOAD_BYTES
from ..models import File, FileEvent
from ..storage_layout import live_path, mirrors_tree, new_blob_key
from . import bucket_usage, detection, locking, storage_ops
from .content_hash import upload_hash
from .events import record_event
from .filetype import pin_viewer_for_upload
from .folder_dates import touch_folders
from .hard_delete import delete_for_good
from .processing_failures import clear_failures
from .quota import check_write_allowed
from .scanning.policy import check_copy_allowed

logger = logging.getLogger(__name__)


def _location(file_obj):
    """Everything a file's blob path is derived from.

    Its place in the tree (``live_path``), and whether it is in the
    trash: trashing leaves the tree path as it was and moves the blob under
    ``trash/`` all the same.
    """
    return (
        file_obj.path,
        file_obj.group_id,
        file_obj.owner_id,
        file_obj.deleted_at,
    )


def _bucket(file_obj):
    """The quota bucket *file_obj* is charged to (see ``services.quota``)."""
    if file_obj.group_id:
        return ("group", file_obj.group_id)
    return ("user", file_obj.owner_id)


def _content_fields(**fields):
    """The columns a content write sets: *fields*, which describe the new
    bytes, and the reset of what was derived from the previous ones."""
    return {
        **fields,
        "has_thumbnail": False,
        "image_edit": None,
        "updated_at": timezone.now(),
    }


def _put_back_blobs(storage, source_path, storage_path, backup_path, moved, backed_up):
    """Undo ``move_content_from``'s storage moves after its rows rolled back."""
    try:
        if moved:
            storage.move(storage_path, source_path)
        if backed_up:
            storage.move(backup_path, storage_path)
    except OSError:
        logger.exception(
            "Could not restore blobs after a failed replace of %s", scrub(storage_path)
        )


def _decodes_as_utf8(content):
    """True when *content* decodes as UTF-8, read chunk by chunk."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        for chunk in content.chunks():
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    finally:
        content.seek(0)
    return True


def _is_note_save(file_obj, content, name):
    """Whether an editor's save keeps *file_obj* the Markdown note it was."""
    return (
        file_obj.type == "markdown"
        and detection.label_from_name(name) == "markdown"
        and _decodes_as_utf8(content)
    )


def update_content(
    file_obj,
    content,
    *,
    name=None,
    mime_type=None,
    acting_user=None,
    expected_hash=None,
    check_quota=True,
    bulk=False,
    edit=False,
    converted_from=None,
):
    """Replace a file's content, updating size, MIME type and hash.

    The row write is a conditional UPDATE, and that is the whole guarantee:
    its WHERE clause carries the lock predicate and the file's being out of
    the trash, plus the caller's ``expected_hash`` when there is one, and a
    statement that matches no row raises instead of writing. Checking any of
    them beforehand cannot serialise it with the write - two callers holding
    the same expectation both pass the check, and a lock taken or a trash
    committed just after it is never seen - whereas here the statement that
    verifies the conditions is the same one that invalidates them, so the
    second caller finds nothing to match. ``SELECT ... FOR UPDATE`` would be
    the obvious alternative and is not available: SQLite backs dev and the
    whole test suite, and has no row locks.

    Where the layout mirrors the tree the row is written before the bytes,
    which is the opposite of what ``save()`` does and is the point: the blob
    lives at a path derived from the file's name and the storage overwrites
    in place, so bytes committed ahead of a refused write would destroy the
    very content the refusal exists to protect. The two commit together, in
    a transaction this method opens itself rather than borrowing from a
    caller: the UPDATE holds the row until the bytes are down, and a storage
    failure takes the row that already points at them with it. Under the
    opaque layout the bytes are stored first (``_store_as_new_blob``).

    Callers that pass no ``expected_hash`` keep last-write-wins against
    other writers. The lock is not theirs to opt out of.

    ``check_quota=False`` is for a caller that has already checked the
    bucket itself, and ``bulk`` for a bulk job, as for ``tree.create_file``.

    ``edit`` marks a save from an editor, which replaces a document with a
    version of itself. A Markdown note saved that way keeps its type without
    content detection, and its processing waits for the editing to settle
    (``record_event``'s ``settle``) instead of running after every autosave.

    ``converted_from`` is the hash of the bytes the new ones were converted
    from (the same content in another format): the rotation and crop the user
    set stay, and the event says so, so that what was derived from that
    content can be kept rather than derived again.
    """
    if check_quota:
        check_write_allowed(
            owner=file_obj.owner_id,
            group=file_obj.group_id,
            additional_bytes=content.size - (file_obj.size or 0),
        )

    name = name or file_obj.name
    note_save = edit and _is_note_save(file_obj, content, name)
    if note_save:
        detected = detection.detect_from_name(name)
        file_type = detected.label
    else:
        detected = detection.detect_from_stream(content, name)
        # Honour the extension when Magika's content label is generic (a
        # sparse ".md" reads as txt) so an edited note keeps type=markdown.
        file_type = detection.refine_with_name(detected.label, name)
    content_field = File._meta.get_field("content")

    def blob_path(row):
        # Where the file's own name puts its blob, whatever the upload
        # was called.
        return content_field.storage.get_available_name(
            content_field.generate_filename(row, row.name),
            max_length=content_field.max_length,
        )

    fields = _content_fields(
        content_hash=upload_hash(content),
        size=content.size,
        mime_type=mime_type or detected.mime_type,
        type=file_type,
        category=detected.group or "unknown",
        viewer=pin_viewer_for_upload(
            file_type, mime_type or getattr(content, "content_type", None)
        ),
        processing_status=File.ProcessingStatus.PENDING,
    )
    if converted_from:
        del fields["image_edit"]
    if not mirrors_tree():
        _store_as_new_blob(file_obj, content, acting_user, expected_hash, fields)
        return _content_written(
            file_obj, acting_user, fields, bulk, note_save, converted_from
        )
    with transaction.atomic():
        _write_content_row(file_obj, acting_user, expected_hash, fields)
        # The path comes from the row as claimed, not from the instance
        # the caller loaded: a rename or a move that committed since has
        # the blob somewhere else, and the claim left ``content`` as that
        # move wrote it.
        current = _claimed_row(file_obj)
        storage_path = blob_path(current)
        if current.content.name != storage_path:
            File.objects.filter(pk=file_obj.pk).update(content=storage_path)
        fields["content"] = storage_path
        stored = content_field.storage.replace(storage_path, content)
        if stored != storage_path:
            # A storage that renames around a collision moved the blob; the
            # row is ours until this block commits, so it can follow.
            File.objects.filter(pk=file_obj.pk).update(content=stored)
            fields["content"] = stored
    return _content_written(
        file_obj, acting_user, fields, bulk, note_save, converted_from
    )


def _store_as_new_blob(file_obj, content, acting_user, expected_hash, fields):
    """Store *content* under a key of its own, then point the row at it.

    The opaque layout's content write. The bytes go first, outside any
    transaction: under a key no row names they replace nothing, so a refused
    write has only its own blob to take back, and neither the row nor
    SQLite's writer is held while they travel. The blob the row named until
    then goes once the UPDATE commits.
    """
    storage = File._meta.get_field("content").storage
    key = storage.save(new_blob_key(), content)
    try:
        with transaction.atomic():
            before = _write_content_row(
                file_obj, acting_user, expected_hash, {**fields, "content": key}
            )
    except BaseException:
        storage_ops.drop_blob(key)
        raise
    fields["content"] = key
    _drop_replaced_blob(before, key)


def _drop_replaced_blob(before, key):
    """Drop the blob a row named until a write pointed it at *key*."""
    previous = before["content"]
    if previous and previous != key:
        storage_ops.drop_blob_on_commit(previous)


def _content_written(file_obj, acting_user, fields, bulk, note_save, converted_from):
    """Bring *file_obj* in line with the row just written, and say so."""
    for field, value in fields.items():
        setattr(file_obj, field, value)
    if file_obj.size:
        FILES_UPLOAD_BYTES.inc(file_obj.size)
    record_event(
        file_obj,
        acting_user,
        FileEvent.Action.CONTENT_REPLACED,
        bulk=bulk,
        settle=note_save,
        converted_from=converted_from,
    )
    return file_obj


def _claimed_row(file_obj):
    """*file_obj*'s row as it stands, read once the caller has claimed it.

    A rename or a move holds the rows it relocates until it commits, so a
    claim that had to wait for one sees it here.
    The bytes then go where the file is now: the path the caller computed
    from the instance it loaded is one that move is about to empty.
    """
    return File.objects.select_related("owner").get(pk=file_obj.pk)


def _write_content_row(file_obj, acting_user, expected_hash, fields):
    """Write the content fields onto the row, or refuse.

    Returns what the row held until then, read under its lock: the blob it
    named among it.

    What the new content makes stale goes in the same transaction, the
    bucket's usage and the processors' failures (new bytes get a fresh
    budget), so that an error there takes the write back rather than
    reporting a write that happened as failed.

    The WHERE clause is the guard. The lock predicate is always in it, and so
    is the file's being out of the trash, which leaves the hash as it was;
    the caller's expectation joins it when there is one, and ``""`` counts as
    an expectation - a row the hash backfill has not reached stores exactly
    that, and a caller that loaded it is entitled to say so.

    The expectation is the version being replaced, not "has anyone touched
    this row": a competing write that stored the bytes the caller started
    from leaves the hash where it was, and the caller is right to proceed -
    there is nothing of the other write left to lose.
    """
    claim = File.objects.filter(pk=file_obj.pk)
    with transaction.atomic():
        # Read under the row lock, so the bucket is charged the difference
        # from the size this write replaces, not from the caller's copy.
        before = (
            claim.select_for_update()
            .values("size", "owner_id", "group_id", "node_type", "content")
            .first()
        )
        claim = claim.filter(deleted_at__isnull=True)
        if expected_hash is not None:
            claim = claim.filter(content_hash=expected_hash)
        # The revision is bumped here rather than listed in *fields*: callers
        # copy those onto their instance, and an F() there is not a value.
        if claim.filter(locking.unlocked_for_q(acting_user)).update(
            **fields, thumbnail_revision=F("thumbnail_revision") + 1
        ):
            if "size" in fields and before["node_type"] == File.NodeType.FILE:
                bucket_usage.charge_row(
                    before["owner_id"],
                    before["group_id"],
                    (fields["size"] or 0) - (before["size"] or 0),
                )
            clear_failures(file_obj)
            return before
    _refuse_write(file_obj, acting_user, expected_hash)


def claim_content(file_obj, acting_user, expected_hash):
    """Hold *file_obj*'s row for a content write later in the caller's
    transaction, or refuse as that write would.

    For a caller that must move things before it writes - a rename, a copy -
    and would otherwise only learn at the write that the row moved on: the
    moves would be done by then, and a rollback does not undo them on storage.
    The claim is a write, so it holds the row (and SQLite's writer) until the
    transaction ends.

    Unlike the write, it holds a trashed row too: what was moved ahead of a
    write the trash refused still has to be put back.
    """
    claimed = (
        File.objects.filter(pk=file_obj.pk, content_hash=expected_hash)
        .filter(locking.unlocked_for_q(acting_user))
        .update(content_hash=F("content_hash"))
    )
    if not claimed:
        _refuse_write(file_obj, acting_user, expected_hash)


def _refuse_write(file_obj, acting_user, expected_hash):
    """Raise what kept a conditional write from matching *file_obj*'s row."""
    # Nothing matched: re-read to say which of the two conditions failed.
    # The read trails the write, so the lock may already be gone by the
    # time it runs - which is why an expectation that still matches is the
    # thing that settles it. Only a version that actually moved is
    # staleness; anything else was the lock, whether or not the holder is
    # still there to be named.
    current = (
        File.objects.select_related("locked_by")
        .filter(pk=file_obj.pk, deleted_at__isnull=True)
        .first()
    )
    if current is None:
        # Deleted or in the trash: the version the caller meant to replace
        # is no longer one a write can reach.
        raise locking.StaleContent("")
    holder = locking.conflicting_lock(current, acting_user)
    if holder is not None:
        raise locking.LockConflict(holder)
    if expected_hash is not None and current.content_hash != expected_hash:
        raise locking.StaleContent(current.content_hash or "")
    raise locking.LockConflict(None)


def replace_content_from(target, source, *, acting_user=None, expected_hash=None):
    """Give *target* the bytes of *source*, streamed into a fresh blob.

    Same contract as ``update_content``: size, type, hash and thumbnail
    state follow the new content, the row keeps its identity, and the write
    is refused rather than landing when the row moved or is locked.
    """
    check_copy_allowed(source)
    with source.content.open("rb") as src:
        return update_content(
            target,
            DjangoFile(src, name=target.name),
            name=target.name,
            mime_type=source.mime_type,
            acting_user=acting_user,
            expected_hash=expected_hash,
        )


def move_content_from(target, source, *, acting_user=None):
    """Give *target* the bytes of *source* by moving them, then drop *source*.

    A move onto a same-name file: *target* keeps its row - its shares,
    tags, comments and history - and the moved file's blob becomes its
    content without being copied, so it charges no second copy to the
    bucket. The moved row is deleted; what it held lives on in *target*.

    Not journaled as a relocation: settling picks a side by the path a row
    names, and here both versions sit at the path *target*'s row names.
    After a crash the set-aside blob stays where the sync will list it,
    rather than being dropped on a guess.
    """
    if _bucket(target) != _bucket(source):
        # Within one bucket the source bytes are already counted.
        check_write_allowed(
            owner=target.owner_id,
            group=target.group_id,
            additional_bytes=(source.size or 0) - (target.size or 0),
        )
    if not mirrors_tree():
        _take_blob_of(target, source, acting_user)
        return
    storage = target.content.storage
    storage_path = live_path(target)
    # A rollback restores rows, not blobs: whatever sat at storage_path is
    # set aside until the commit, so a failure can put both blobs back. A
    # short name of its own: the target's name plus a suffix can pass the
    # limit a name segment has.
    backup_path = posixpath.join(
        posixpath.dirname(storage_path), f".{uuid.uuid4().hex}.bak"
    )
    backed_up = moved = False
    source_path = source.content.name
    try:
        with transaction.atomic():
            # What the source holds now: a write that landed since the
            # caller loaded it changed the bytes at its path and their row.
            held = _held_content(source)
            source_path = held["content"]
            replace_content_storage(
                target,
                storage_path=storage_path,
                size=held["size"],
                content_hash=held["content_hash"],
                viewer=held["viewer"],
                text=detection.reads_as_text(held["type"] or ""),
                acting_user=acting_user,
            )
            if storage.exists(storage_path):
                storage.move(storage_path, backup_path)
                backed_up = True
            storage.move(source_path, storage_path)
            moved = True
            # The blob has moved, so the row's storage cleanup finds nothing.
            delete_for_good(source, acting_user=acting_user)
            touch_folders(source.parent_id)
    except BaseException:
        _put_back_blobs(
            storage, source_path, storage_path, backup_path, moved, backed_up
        )
        raise
    if backed_up:
        try:
            storage.delete(backup_path)
        except OSError:
            logger.warning("Could not remove replaced blob %s", scrub(backup_path))


def _held_content(source):
    """The content columns of *source*'s row, locked until the transaction
    ends; StaleContent when the row or its blob is gone."""
    held = (
        File.objects.select_for_update()
        .filter(pk=source.pk)
        .values("content", "size", "content_hash", "viewer", "type")
        .first()
    )
    if held is None or not held["content"]:
        raise locking.StaleContent("")
    return held


def _take_blob_of(target, source, acting_user):
    """Point *target* at *source*'s blob, then drop *source*.

    ``move_content_from`` under the opaque layout, where the blob stays
    under its key: the rows change hands and nothing is moved.
    """
    with transaction.atomic():
        # What the source holds now, held until its row is gone. A write
        # that landed since the caller loaded it stored its bytes under
        # another key and dropped the one that copy names.
        held = _held_content(source)
        replace_content_storage(
            target,
            storage_path=held["content"],
            size=held["size"],
            content_hash=held["content_hash"],
            viewer=held["viewer"],
            text=detection.reads_as_text(held["type"] or ""),
            acting_user=acting_user,
        )
        # The blob is the target's now: the source's row must not take it
        # along when its deletion cleans up after it.
        File.objects.filter(pk=source.pk).update(content="")
        source.content = None
        delete_for_good(source, acting_user=acting_user)
        touch_folders(source.parent_id)


def replace_content_storage(
    file_obj,
    *,
    storage_path,
    size,
    content_hash,
    viewer="",
    acting_user=None,
    expected_hash=None,
    text=None,
):
    """Point *file_obj* at content already written to *storage_path*.

    The caller streamed the bytes and is the only one that saw them, so it
    also supplies their *content_hash* - and, when its own client asked to
    be refused rather than to overwrite a newer version, the
    ``expected_hash`` that write is replacing. That is what lets a mounted
    client carry a precondition through an upload that takes minutes.

    The ordering constraint is the caller's here, where the layout mirrors
    the tree: the bytes must not be moved into place until this returns, or
    a refused write has already overwritten the content it was refused for.
    Under the opaque layout *storage_path* is a key of its own, and the blob
    the row named until then is dropped once the caller's transaction
    commits.

    *storage_path* was derived from *file_obj* as the caller holds it, so
    a rename or a move that committed while the claim waited makes it a
    path that move is emptying: that refuses with ``Relocated``. A file
    trashed meanwhile is refused by the claim, as a deleted one is.

    *viewer* is the pin the new bytes carry, empty to derive it from their
    type: a pin chosen for the previous content does not describe them.
    *text* is whether the caller saw text in them, which settles an
    extension two formats share (a ``.ts``): see detection.label_from_name.
    """
    detected = detection.detect_from_name(file_obj.name, text)
    fields = _content_fields(
        content=storage_path,
        content_hash=content_hash,
        size=size,
        mime_type=detected.mime_type,
        type=detected.label,
        category=detected.group or "unknown",
        viewer=viewer,
        processing_status=File.ProcessingStatus.PENDING,
    )
    with transaction.atomic():
        before = _write_content_row(file_obj, acting_user, expected_hash, fields)
        if _location(_claimed_row(file_obj)) != _location(file_obj):
            raise locking.Relocated()
        if not mirrors_tree():
            _drop_replaced_blob(before, storage_path)
    for field, value in fields.items():
        setattr(file_obj, field, value)
    if size:
        FILES_UPLOAD_BYTES.inc(size)
    record_event(file_obj, acting_user, FileEvent.Action.CONTENT_REPLACED)
    return file_obj
