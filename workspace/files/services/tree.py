"""The tree's own operations: creating, moving, renaming and copying nodes.

Each one writes the rows first and the bytes last, records the event, and
refuses what would break the tree (a taken name, a full bucket, a group's
root folder leaving its place). None of them asks who is acting: a caller
working on a user's behalf goes through ``transfers`` and ``trash``, which
ask the action registry and the lock before calling here.
"""

import logging
import posixpath
from contextlib import nullcontext
from itertools import pairwise

from django.db import transaction
from django.db.models import F
from django.utils.translation import gettext

from workspace.common.logging import scrub

from ..metrics import FILES_UPLOAD_BYTES
from ..models import File, FileEvent, canonical_name
from ..queries import can_create_in
from ..storage_layout import live_path
from . import bucket_usage, detection, names, storage_ops
from .content_hash import hash_storage_file, upload_hash
from .events import record_event
from .filetype import pin_viewer_for_upload
from .folder_dates import touch_folders
from .quota import check_write_allowed, subtree_bytes
from .scanning.policy import check_copy_allowed

logger = logging.getLogger(__name__)


class GroupRootFolder(ValueError):
    """A group's root folder was asked to leave its place.

    The root is the group's whole tree: moving it re-owns the subtree to the
    mover and drops the group, trashing it takes every member's files with it.
    """


class MovedMeanwhile(Exception):
    """A move was refused because the node changed folder since it was loaded.

    Everything the move works out - the bytes' current path, the subtree, the
    folder it leaves - comes from the caller's copy of the node, which no
    longer describes it.
    """

    def __init__(self):
        super().__init__("The item was moved since it was loaded.")


class GroupMismatch(ValueError):
    """A node was asked to join a group other than its parent folder's."""

    def __init__(self, message="The group must be the parent folder's group."):
        super().__init__(message)


def new_owner_on_move(file_obj, new_parent, acting_user):
    """Who a move under *new_parent* hands *file_obj* to, or None.

    A node leaving a group folder becomes the personal node of whoever moved
    it; any other move leaves its owner alone.
    """
    leaves_group = file_obj.group_id and not (
        new_parent is not None and new_parent.group_id
    )
    return acting_user if (leaves_group and acting_user) else None


def is_group_root(file_obj):
    """Whether *file_obj* is a group's root folder, which stays where it is."""
    return bool(file_obj.group_id) and file_obj.parent_id is None


def node_group(parent, group):
    """The group a node created under *parent* belongs to.

    Under a parent it is the parent's, whatever the caller asked for;
    asking for another one raises ``GroupMismatch``. At the root it is
    *group*, which the caller has checked membership of.
    """
    if parent is None:
        return group
    if group is not None and getattr(group, "pk", group) != parent.group_id:
        raise GroupMismatch()
    return parent.group


def create_file(
    owner,
    name,
    parent=None,
    *,
    content=None,
    mime_type=None,
    group=None,
    viewer=None,
    acting_user=None,
    check_quota=True,
    keep_both=False,
    live_parent=False,
    bulk=False,
):
    """Create a new file record, optionally with uploaded content.

    ``viewer`` pins a viewer slug explicitly; None derives it from the
    declared media type. Callers copying an existing row pass the source's
    pin, which the declared type can no longer reconstruct (a voice message
    is stored as ``video/webm``).

    ``check_quota=False`` is for a caller that has already charged these
    exact bytes to the bucket itself - the archive extraction loop, which
    would otherwise re-aggregate the bucket once per entry. Every other
    caller leaves it on: this is where a write is refused.

    A taken name raises ``NameTaken``, unless ``keep_both`` asks for the
    first free ``name (Copy N)`` instead - the returned row says which.

    ``live_parent=True`` raises ``ParentGone`` when the parent was trashed
    since the caller read it: see ``names.insert_node``.

    ``bulk=True`` is for a long job creating many files nobody waits on one
    by one (an import): see ``record_event``.
    """
    name = canonical_name(name)
    group = node_group(parent, group)

    # Before the detection and hashing passes read the stream. Not the
    # guarantee - the INSERT is - but it spares the loser of a known
    # collision both passes.
    if not keep_both:
        names.check_name_available(owner, parent, name, File.NodeType.FILE, group=group)
    if check_quota:
        check_write_allowed(
            owner=owner,
            group=group,
            additional_bytes=content.size if content is not None else 0,
        )

    if content is not None:
        detected = detection.detect_from_stream(content, name)
        content_hash = upload_hash(content)
    else:
        # Created empty: whatever it will hold is typed in, so it is text.
        detected = detection.detect_from_name(name, text=True)
        content_hash = ""

    # Magika reads a sparse ".md" as txt; honour the extension for the
    # stored label so notes stay discoverable (the notes browser and the
    # [[ search both filter on type=markdown).
    label = detection.refine_with_name(detected.label, name)

    # The declared media type is the only signal that can tell an
    # audio-only container from a video one; acting on it is a display
    # decision, so it pins a viewer instead of rewriting the detection.
    if viewer is None:
        declared_mime = mime_type or getattr(content, "content_type", None)
        viewer = pin_viewer_for_upload(label, declared_mime)

    if not mime_type:
        mime_type = detected.mime_type

    size = content.size if content is not None else None

    file_obj = File(
        owner=owner,
        name=name,
        node_type=File.NodeType.FILE,
        parent=parent,
        mime_type=mime_type or "application/octet-stream",
        type=label,
        category=detected.group or "unknown",
        viewer=viewer,
        size=size,
        content_hash=content_hash,
        group=group,
        processing_status=(
            File.ProcessingStatus.PENDING
            if content is not None
            else File.ProcessingStatus.READY
        ),
    )
    if keep_both:
        names.insert_node_keeping_both(file_obj, content)
    else:
        names.insert_node(file_obj, content, live_parent=live_parent)
    if size:
        FILES_UPLOAD_BYTES.inc(size)
    record_event(file_obj, acting_user or owner, FileEvent.Action.CREATED, bulk=bulk)
    return file_obj


def create_folder(
    owner,
    name,
    parent=None,
    *,
    icon=None,
    color=None,
    group=None,
    acting_user=None,
    live_parent=False,
    bulk=False,
):
    """Create a new folder record and its directory, or neither.

    ``live_parent`` and ``bulk`` as for ``create_file``.
    """
    name = canonical_name(name)
    group = node_group(parent, group)

    names.check_name_available(owner, parent, name, File.NodeType.FOLDER, group=group)

    folder = File(
        owner=owner,
        name=name,
        node_type=File.NodeType.FOLDER,
        parent=parent,
        icon=icon,
        color=color,
        group=group,
    )
    with transaction.atomic():
        names.insert_node(folder, live_parent=live_parent)
        storage_ops.ensure_folder_on_storage(folder)
    record_event(folder, acting_user or owner, FileEvent.Action.CREATED, bulk=bulk)
    return folder


def register_disk_file(
    owner,
    name,
    parent,
    content_path,
    *,
    mime_type=None,
    size=None,
    acting_user=None,
):
    """Register a file that already exists on disk (used by sync).

    *content_path* names the blob as it is stored, which the caller
    has put under the composed *name* first.

    The hash is read before any lock is taken: hashing a large file takes
    seconds, and a lock held that long stalls every writer of the tree.
    The insert then locks *parent* and the folders above it and checks the
    folder is still where *content_path* puts it: a rename or move committed
    in between would register the row at a place the bytes have left, and the
    next sync sees the name on both sides and leaves it unreadable there.
    Returns None then, or while another writer holds one of them - the next
    sync reads the file where the folder is now.
    """
    name = canonical_name(name)
    detected = detection.detect_from_name(name)
    if not mime_type:
        mime_type = detected.mime_type

    names.check_name_available(owner, parent, name, File.NodeType.FILE)

    file_obj = File(
        owner=owner,
        name=name,
        node_type=File.NodeType.FILE,
        parent=parent,
        mime_type=mime_type,
        type=detected.label,
        category=detected.group or "unknown",
        size=size,
        processing_status=File.ProcessingStatus.PENDING,
    )
    file_obj.content.name = content_path
    try:
        file_obj.content_hash = hash_storage_file(
            file_obj.content.storage, content_path
        )
    except OSError as e:
        # The row is still worth registering; the backfill command
        # picks the hash up later.
        logger.warning("Cannot hash disk file %s: %s", scrub(content_path), scrub(e))

    if parent is not None:
        with transaction.atomic():
            folder = _lock_folder(parent.pk)
            if folder is None or not _folder_still_holds(folder, content_path):
                logger.info(
                    "Folder moved or busy, left to the next sync: %s",
                    scrub(content_path),
                )
                return None
            names.insert_node(file_obj)
    else:
        names.insert_node(file_obj)
    record_event(file_obj, acting_user, FileEvent.Action.CREATED)
    return file_obj


def _folder_still_holds(folder, content_path):
    """Whether *folder* is still the folder *content_path* sits under."""
    return folder.deleted_at is None and live_path(folder) == posixpath.dirname(
        content_path
    )


def _lock_folder(parent_pk):
    """Lock the folder *parent_pk* and every folder above it, without waiting.

    Returns the locked folder's row, or None when the chain is not to be had:
    a folder of it is gone, changed parents since the walk up, or is held by
    another writer.

    A rename, move or trashing of a folder above takes that folder's row lock
    before it rewrites the rows below it, so a registration holding the whole
    chain makes it wait for the insert to commit, and the rewrite - every
    statement of which then reads a snapshot that holds the new row -
    carries the row along. Locking the folder alone would let the rewrite
    run against a snapshot without the row, leaving it at a path the bytes
    have left.

    Those writers take a folder and then its parent, which they date, or a
    folder and then what is below it: no order of ours suits both, and
    waiting for one lock while holding another could deadlock with them.
    """
    chain = _folder_chain(parent_pk)
    if chain is None:
        return None
    locked = {
        folder.pk: folder
        for folder in File.objects.select_for_update(
            of=("self",), skip_locked=True, no_key=True
        )
        .select_related("owner")
        .filter(pk__in=chain)
    }
    # The links were read before the locks: a folder that left for another
    # parent meanwhile has one above it that is not held.
    for pk, above in pairwise([*chain, None]):
        if pk not in locked or locked[pk].parent_id != above:
            return None
    return locked[parent_pk]


def _folder_chain(parent_pk):
    """The keys of the folder *parent_pk* and of those above it, nearest first.

    None when one of them is gone.
    """
    chain = []
    pk = parent_pk
    while pk is not None:
        above = File.objects.filter(pk=pk).values_list("parent_id", flat=True)[:1]
        if not above:
            return None
        chain.append(pk)
        pk = above[0]
    return chain


def check_move_allowed(file_obj, new_parent, *, acting_user=None):
    """Raise ``QuotaExceeded`` when moving *file_obj* under *new_parent* would not fit."""
    new_group = new_parent.group if new_parent else None
    old_group = file_obj.group
    new_owner = new_owner_on_move(file_obj, new_parent, acting_user)

    # Only a group change moves bytes between buckets. The owner charged
    # is the one the move will assign, not necessarily the current one.
    if (old_group.pk if old_group else None) != (new_group.pk if new_group else None):
        check_write_allowed(
            owner=new_owner or file_obj.owner_id,
            group=new_group,
            # Trashed descendants travel with the subtree.
            additional_bytes=subtree_bytes(file_obj, include_trashed=True),
        )


def validate_move_target(file_obj, new_parent, user=None):
    """Raise ``ValueError`` if *user* may not move *file_obj* under *new_parent*.

    The target must be a folder *user* could create in. Without a user the
    owner stands in for a personal target, and a group target is refused:
    nothing proves a membership.
    """
    if new_parent is None:
        return
    if is_group_root(file_obj):
        raise GroupRootFolder(gettext("A group's root folder cannot be moved."))
    names.validate_move_target(file_obj, new_parent)
    if user is None:
        if new_parent.group_id:
            raise ValueError(gettext("You are not a member of this group."))
        user = file_obj.owner
    if not can_create_in(user, new_parent):
        raise ValueError(gettext("You cannot move items into this folder."))


@transaction.atomic
def move(file_obj, new_parent, *, acting_user=None):
    """Move a file or folder to a new parent, handling physical storage."""
    new_parent_id = new_parent.pk if new_parent else None
    old_parent_id = _stored_parent_id(file_obj)
    if old_parent_id == new_parent_id:
        return
    if old_parent_id != file_obj.parent_id:
        raise MovedMeanwhile()
    if is_group_root(file_obj):
        raise GroupRootFolder(gettext("A group's root folder cannot be moved."))

    new_group = new_parent.group if new_parent else None
    old_group = file_obj.group

    # The destination namespace is the new owner's, not the current one's.
    new_owner = new_owner_on_move(file_obj, new_parent, acting_user)

    names.check_name_available(
        new_owner or file_obj.owner,
        new_parent,
        file_obj.name,
        file_obj.node_type,
        exclude_pk=file_obj.pk,
    )
    check_move_allowed(file_obj, new_parent, acting_user=acting_user)

    # Rows first, bytes last: the rows are what reserve the name, and a
    # refusal must find the bytes where they were. Only the columns this
    # move changes - a bare save() would write back a content write or a
    # lock that landed meanwhile.
    source = storage_ops.current_node_path(file_obj)
    changes_bucket = (old_group.pk if old_group else None) != (
        new_group.pk if new_group else None
    )
    # The subtree's rows, listed before the move rewrites their paths. Looked
    # up afterwards, the new path can name other rows of the tree they leave:
    # a group folder moved to the root under its group root's name would take
    # the whole group along. A list, not a queryset: a subquery would only be
    # read once the paths have moved.
    subtree = (
        list(
            File.objects.filter(file_obj._descendant_filter()).values_list(
                "pk", flat=True
            )
        )
        if changes_bucket
        else []
    )
    usage = (
        bucket_usage.tracking(lambda: File.objects.filter(pk__in=subtree))
        if changes_bucket
        else nullcontext()
    )
    with (
        usage,
        names.name_claim(new_owner or file_obj.owner, new_parent, file_obj.name),
    ):
        # The node's parent, owner and group change in one statement: at the
        # root with its group still set, its row would be a second root
        # folder for that group.
        file_obj.parent = new_parent
        moved_fields = ["parent"]
        handed_over = {}
        if new_owner:
            file_obj.owner = new_owner
            moved_fields.append("owner")
            # The old owner's events become foreign to the new one: an
            # overestimate of last_foreign_event_at is safe, a stale one
            # hides them.
            handed_over.update(
                owner=new_owner, last_foreign_event_at=F("last_event_at")
            )
        if changes_bucket:
            file_obj.group = new_group
            moved_fields.append("group")
            handed_over["group"] = new_group
        file_obj.save(update_fields=moved_fields)
        if handed_over:
            # Every member's rows in the subtree follow the node.
            File.objects.filter(pk__in=subtree).update(**handed_over)
    touch_folders(old_parent_id, new_parent_id)
    if source:
        storage_ops.move_node_storage(
            file_obj, source, storage_ops.node_storage_path(file_obj)
        )

    record_event(
        file_obj,
        acting_user,
        FileEvent.Action.MOVED,
        {
            "old_parent_id": str(old_parent_id) if old_parent_id else None,
            "new_parent_id": str(new_parent_id) if new_parent_id else None,
        },
    )


def _stored_parent_id(file_obj):
    """The folder *file_obj*'s row is in now, locked until the move commits.

    The lock is what keeps the row under that folder until the parent is
    written: on PostgreSQL a concurrent move waits for this one and then
    reads where it left the node; on SQLite every transaction begins
    IMMEDIATE, so no other writer runs in between at all.
    """
    return (
        File.objects.select_for_update()
        .filter(pk=file_obj.pk)
        .values_list("parent_id", flat=True)
        .get()
    )


@transaction.atomic
def rename(file_obj, new_name, *, acting_user=None):
    """Rename a file or folder, moving physical storage files as needed."""
    old_name = file_obj.name
    new_name = canonical_name(new_name)
    if old_name == new_name:
        return file_obj
    if is_group_root(file_obj):
        raise GroupRootFolder(gettext("A group's root folder cannot be renamed."))

    names.check_name_available(
        file_obj.owner,
        file_obj.parent,
        new_name,
        file_obj.node_type,
        exclude_pk=file_obj.pk,
    )

    # Rows first, bytes last, as in ``move``. The name and the path it
    # derives, and nothing else.
    source = storage_ops.current_node_path(file_obj)
    file_obj.name = new_name
    with names.name_claim(file_obj.owner, file_obj.parent, new_name):
        file_obj.save(update_fields=["name"])
    touch_folders(file_obj.parent_id)
    if source:
        storage_ops.move_node_storage(
            file_obj, source, storage_ops.node_storage_path(file_obj)
        )
    record_event(
        file_obj,
        acting_user,
        FileEvent.Action.RENAMED,
        {
            "old_name": old_name,
            "new_name": new_name,
        },
    )
    return file_obj


def copy(
    file_obj,
    target_parent,
    owner,
    *,
    name=None,
    acting_user=None,
    checkpoint=None,
    left_out=None,
):
    """Recursively copy a file or folder to *target_parent*.

    The copy is named *name*, *file_obj*'s own name by default, or the next
    free variant of it when the destination already holds it. Blocked
    descendants of a folder are left behind, appended to *left_out* when a
    list is given; a blocked file raises ``QuarantinedSource``. *checkpoint* is called with each node once it is
    copied and may raise to abandon the copy, which then leaves nothing
    behind.
    """
    check_copy_allowed(file_obj)
    check_write_allowed(
        owner=owner,
        group=target_parent.group if target_parent is not None else None,
        # copy_node only duplicates live descendants.
        additional_bytes=subtree_bytes(file_obj, include_trashed=False),
    )
    copied = storage_ops.copy_node(
        file_obj,
        target_parent,
        owner,
        name=name,
        checkpoint=checkpoint,
        left_out=left_out,
    )
    record_event(
        copied,
        acting_user or owner,
        FileEvent.Action.CREATED,
        {
            "source_uuid": str(file_obj.uuid),
            "source_name": file_obj.name,
        },
    )
    return copied
