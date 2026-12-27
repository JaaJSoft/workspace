"""Copying or moving one node into a folder, on a user's behalf.

Every path that copies or moves a node for a user comes here, so the guards
and the name-conflict rules exist once. A refusal the caller can explain is a
:class:`~.refusals.Refused`; anything else that escapes is a failure nobody
planned for.
"""

from collections import namedtuple
from contextlib import contextmanager
from enum import StrEnum

from django.db import transaction

from ..models import File, canonical_name
from ..queries import FilePermission, get_permission
from . import tree
from .announcements import announce_replaced
from .content_writes import move_content_from, replace_content_from
from .hard_delete import delete_for_good_in_batches
from .names import (
    NameTaken,
    available_file_name,
    find_name_conflict,
    find_node_conflict,
)
from .quota import check_write_allowed, subtree_bytes
from .refusals import (
    Refusal,
    Refused,
    refusals,
    require_action,
    require_destination,
    require_unlocked,
)
from .scanning.policy import QuarantinedSource
from .trash import trash_item
from .tree import GroupRootFolder, new_owner_on_move
from .tree_locks import lock_in_tree, refresh_place


class OnConflict(StrEnum):
    """What to do when the destination already holds the name."""

    RENAME = "rename"
    REPLACE = "replace"
    SKIP = "skip"
    ERROR = "error"


class Outcome(StrEnum):
    DONE = "done"
    REPLACED = "replaced"
    RENAMED = "renamed"
    SKIPPED = "skipped"


# ``node`` is what the transfer left in the destination: the copy, the moved
# node, or the file whose content was replaced. None when it was skipped.
# ``left_out`` holds the files in quarantine a folder copy left behind.
TransferResult = namedtuple("TransferResult", "outcome node left_out", defaults=((),))


def _require_target(user, node, parent):
    require_destination(user, parent)
    if parent is not None and node.node_type == File.NodeType.FOLDER:
        # ``path`` is denormalized and may still be None on a folder created
        # a moment ago.
        node_path = node.path
        parent_path = parent.path
        if parent.pk == node.pk or parent_path.startswith(f"{node_path}/"):
            raise Refused(Refusal.INTO_ITSELF)


def _require_replaceable(user, existing, source):
    if not source.content:
        raise Refused(Refusal.NO_CONTENT)
    permission = get_permission(user, existing)
    if permission is None or permission < FilePermission.WRITE:
        raise Refused(Refusal.NOT_REPLACEABLE)
    require_unlocked(user, existing)


def copy_item(
    user,
    node,
    parent,
    on_conflict=OnConflict.RENAME,
    *,
    name=None,
    checkpoint=None,
):
    """Copy *node* under *parent* (None for the user's root), named *name*.

    *name* defaults to the node's own. Only a file can replace, skip or be
    refused on a taken name; a folder or a shortcut is always stored under a
    free one. *checkpoint* is handed to ``tree.copy``. A folder is copied
    without the files the scanning policy blocks, which the result lists.
    """
    require_action("copy", user, node)
    _require_target(user, node, parent)
    wanted = canonical_name(name) if name is not None else node.name

    if on_conflict != OnConflict.RENAME and node.node_type == File.NodeType.FILE:
        existing = find_name_conflict(user, parent, wanted, exclude_pk=node.pk)
        if existing is not None:
            if on_conflict == OnConflict.SKIP:
                return TransferResult(Outcome.SKIPPED, None)
            if on_conflict == OnConflict.ERROR:
                raise Refused(Refusal.NAME_TAKEN)
            return _copy_onto(user, node, existing)

    left_out = []
    with refusals():
        copied = tree.copy(
            node,
            parent,
            user,
            name=wanted,
            acting_user=user,
            checkpoint=checkpoint,
            left_out=left_out,
        )
    # A duplicate made next to its source is named "(Copy)" by design: that
    # is not a conflict the user has to hear about.
    same_folder = node.parent_id == (parent.pk if parent is not None else None)
    renamed = copied.name != wanted and not same_folder
    outcome = Outcome.RENAMED if renamed else Outcome.DONE
    return TransferResult(outcome, copied, tuple(left_out))


def _copy_onto(user, node, existing):
    _require_replaceable(user, existing, node)
    with refusals():
        replace_content_from(existing, node, acting_user=user)
    announce_replaced(existing, user)
    return TransferResult(Outcome.REPLACED, existing)


def _hands_over_content(node, existing):
    """Whether *node* replaces *existing* by giving it its bytes.

    A file that was never written has none to give: it takes the place of the
    other instead.
    """
    return node.is_file() and existing.is_file() and bool(node.content)


def _require_apart(node, existing):
    """Refuse to put *node* in the place of itself or of a folder it is in."""
    if existing.pk == node.pk or (
        File.objects.filter(
            existing._descendant_filter(include_self=False), pk=node.pk
        ).exists()
    ):
        raise Refused(Refusal.INTO_ITSELF)


def _require_trashable(user, *nodes):
    for node in nodes:
        require_action("delete", user, node)
        require_unlocked(user, node)


def _live_members(folder):
    return File.objects.filter(parent=folder, deleted_at__isnull=True)


def copy_in_place_of(user, node, existing, *, with_members=True):
    """Copy *node* where *existing* is, whatever kind each of them is.

    A file takes the content of the file copied over it. A folder keeps its
    row and holds a copy of the other's members instead of its own, which go
    to the trash. Otherwise *existing* goes to the trash and the copy has its
    place. ``with_members=False`` copies a folder empty.

    Refused or failed, it leaves *existing* and what it holds as they were.
    """
    require_action("copy", user, node)
    _require_apart(node, existing)
    if _hands_over_content(node, existing):
        return _copy_onto(user, node, existing)
    if node.is_folder() and existing.is_folder():
        return _refill(user, node, existing, with_members)

    parent = existing.parent
    _require_trashable(user, existing)
    _require_target(user, node, parent)
    if node.is_folder() and not with_members:
        return _empty_folder_in_place_of(user, existing)
    _require_room(user, node, parent)
    left_out = []
    with _taking_back(user) as copies, refusals():
        copied = tree.copy(node, parent, user, acting_user=user, left_out=left_out)
        copies.append((copied, existing.name))
        _put_in_place(user, existing, copies)
    return TransferResult(Outcome.REPLACED, copied, tuple(left_out))


def _refill(user, node, folder, with_members):
    """Have *folder* hold a copy of what *node* holds, and nothing else."""
    _require_target(user, node, folder)
    # Asked now as well as when they go: what is about to be refused is not
    # worth copying a whole folder for.
    _require_trashable(user, *_live_members(folder))
    members = []
    if with_members:
        _require_room(user, node, folder)
        members = list(_live_members(node))
    left_out = []
    with _taking_back(user) as copies, refusals():
        for member in members:
            try:
                copied = tree.copy(
                    member, folder, user, acting_user=user, left_out=left_out
                )
            except QuarantinedSource:
                left_out.append(member)
            else:
                copies.append((copied, member.name))
        _put_in_place(user, folder, copies, members_only=True)
    return TransferResult(Outcome.REPLACED, folder, tuple(left_out))


@transaction.atomic
def _empty_folder_in_place_of(user, existing):
    _clear_place(user, existing)
    with refusals():
        folder = tree.create_folder(
            user, existing.name, parent=existing.parent, acting_user=user
        )
    return TransferResult(Outcome.REPLACED, folder)


def _require_room(user, node, parent):
    with refusals():
        check_write_allowed(
            owner=user,
            group=parent.group if parent is not None else None,
            additional_bytes=subtree_bytes(node, include_trashed=False),
        )


@contextmanager
def _taking_back(user):
    """Delete the copies listed in the block, as ``(node, name)``, if it fails.

    The bytes are copied ahead of the transaction that puts the copies in
    place, which would hold SQLite's write lock all along. They wait next to
    what they replace, under names that are free.
    """
    copies = []
    try:
        yield copies
    except Exception:
        # Read again from the database: a rename that was rolled back leaves
        # its instance naming the blob it was to replace.
        delete_for_good_in_batches(
            File.objects.filter(pk__in=[copied.pk for copied, _ in copies]),
            acting_user=user,
        )
        raise


@transaction.atomic
def _put_in_place(user, existing, copies, *, members_only=False):
    """Give each of *copies* its name, once what holds it is in the trash."""
    _clear_place(user, existing, copies, members_only=members_only)
    for copied, name in copies:
        tree.rename(copied, name, acting_user=user)


def _clear_place(user, existing, copies=(), *, members_only=False):
    """Trash *existing*, or only what it holds besides *copies*.

    To call in a transaction. Everything that could refuse is asked before
    the first node goes: on a disk, a rollback does not bring its blob back.
    """
    place = (existing.parent_id, existing.name)
    made = [copied.pk for copied, _ in copies]
    lock_in_tree(existing.pk, *made)
    refresh_place(existing)
    if existing.deleted_at is not None or place != (existing.parent_id, existing.name):
        raise Refused(Refusal.STALE)
    replaced = [existing]
    if members_only:
        replaced = list(_live_members(existing).exclude(pk__in=made))
    _require_trashable(user, *replaced)
    for node in replaced:
        trash_item(user, node)


def move_in_place_of(user, node, existing):
    """Move *node* where *existing* is, whatever kind each of them is.

    A file takes the content of the file moved over it (:func:`move_onto`).
    Otherwise *existing* goes to the trash and *node* has its place. Refused,
    it leaves both where they were.
    """
    if existing.pk != node.pk and _hands_over_content(node, existing):
        return move_onto(user, node, existing)
    _take_place(user, node, existing)
    return TransferResult(Outcome.REPLACED, node)


@transaction.atomic
def _take_place(user, node, existing):
    lock_in_tree(node.pk, existing.pk)
    refresh_place(node, existing)
    # Everything that could refuse, before the first node goes: on a disk, a
    # rollback does not bring its blob back.
    _require_apart(node, existing)
    _require_trashable(user, existing)
    parent, name = existing.parent, existing.name
    _require_movable(user, node, parent, name)
    with refusals():
        tree.check_move_allowed(node, parent, acting_user=user)
    trash_item(user, existing)
    _move(user, node, parent, OnConflict.ERROR, name)


def move_onto(user, node, existing):
    """Move the file *node* onto the file *existing*, which takes its bytes.

    The file in place keeps its row - shares, tags, comments, history - and
    the moved one is gone: its content now lives on in *existing*. What a
    move replacing a same-name file does, and what an editor saving by
    renaming a temporary file over a document does.
    """
    _move_onto(user, node, existing)
    announce_replaced(existing, user)
    return TransferResult(Outcome.REPLACED, existing)


@transaction.atomic
def _move_onto(user, node, existing):
    lock_in_tree(node.pk, existing.pk)
    refresh_place(existing)
    require_action("cut", user, node)
    require_unlocked(user, node)
    _require_replaceable(user, existing, node)
    with refusals():
        move_content_from(existing, node, acting_user=user)


def move_item(user, node, parent, on_conflict=OnConflict.ERROR, *, name=None):
    """Move *node* under *parent* (None for the user's root), named *name*.

    *name* defaults to the node's own; a move to its own folder under another
    name is a rename. Replacing a same-name file hands it the moved file's
    bytes: the file in place keeps its row, the moved one is gone.
    """
    result = _move(user, node, parent, on_conflict, name)
    if result.outcome == Outcome.REPLACED:
        # Outside the transaction: nobody should be told about a replacement
        # that could still roll back.
        announce_replaced(result.node, user)
    return result


def _is_in(node, parent):
    return node.parent_id == (parent.pk if parent is not None else None)


def _require_movable(user, node, parent, wanted):
    """Refuse unless *user* may move *node* under *parent*, as *wanted*.

    Whether the name is free and the bytes fit is asked by the move itself.
    """
    require_action("cut", user, node)
    if wanted != node.name:
        require_action("rename", user, node)
    if not _is_in(node, parent):
        _require_target(user, node, parent)
        try:
            tree.validate_move_target(node, parent, user=user)
        except GroupRootFolder as error:
            raise Refused(Refusal.GROUP_ROOT) from error
        except ValueError as error:
            raise Refused(Refusal.TARGET) from error
    elif wanted == node.name:
        return  # nothing changes, whoever holds it
    require_unlocked(user, node)


@transaction.atomic
def _move(user, node, parent, on_conflict, name):
    # Up front, for the rename and the move it may take: each locks what it
    # touches, and the second would do so out of order.
    lock_in_tree(node.pk, parent.pk if parent is not None else None)
    wanted = canonical_name(name) if name is not None else node.name
    _require_movable(user, node, parent, wanted)
    staying = _is_in(node, parent)
    if staying and wanted == node.name:
        return TransferResult(Outcome.SKIPPED, None)

    # The names it competes with are those of whoever owns it once moved.
    owner = new_owner_on_move(node, parent, user) or node.owner

    outcome = Outcome.DONE
    if node.node_type == File.NodeType.FILE:
        conflict = find_name_conflict(owner, parent, wanted, exclude_pk=node.pk)
    else:
        conflict = find_node_conflict(owner, parent, wanted, exclude_pk=node.pk)

    if conflict is not None:
        if on_conflict == OnConflict.SKIP:
            return TransferResult(Outcome.SKIPPED, None)
        replacing = (
            on_conflict == OnConflict.REPLACE
            and node.node_type == File.NodeType.FILE
            and conflict.node_type == File.NodeType.FILE
        )
        if replacing:
            _move_onto(user, node, conflict)
            return TransferResult(Outcome.REPLACED, conflict)
        if on_conflict != OnConflict.RENAME:
            # Chained so a caller can tell a folder holding the name from a file.
            raise Refused(Refusal.NAME_TAKEN) from NameTaken(
                held_by_folder=conflict.node_type == File.NodeType.FOLDER
            )
        # Renamed before it leaves, so the name has to be free in the folder
        # it is still in as well.
        wanted = available_file_name(owner, parent, wanted, avoiding=(node.parent,))
        outcome = Outcome.RENAMED

    try:
        with refusals():
            _relocate(user, node, parent, wanted, staying)
    except Refused as refusal:
        # A name taken between the look and the move.
        if refusal.reason == Refusal.NAME_TAKEN and on_conflict == OnConflict.SKIP:
            return TransferResult(Outcome.SKIPPED, None)
        raise
    return TransferResult(outcome, node)


def _relocate(user, node, parent, name, staying):
    """Give *node* its new *name* and *parent*, in an order that cannot collide.

    Renaming first collides with a sibling in the current folder that holds
    the new name; moving first collides with a node of the destination
    holding the current one. Renaming first is the default, and the
    destination was checked for the new name already.
    """
    if staying:
        tree.rename(node, name, acting_user=user)
        return
    # The rename moves the blob outside any transaction, so whatever would
    # refuse the move must refuse before it.
    tree.check_move_allowed(node, parent, acting_user=user)
    renaming = name != node.name
    rename_first = not (
        renaming
        and find_node_conflict(node.owner, node.parent, name, exclude_pk=node.pk)
    )
    if renaming and rename_first:
        tree.rename(node, name, acting_user=user)
    tree.move(node, parent, acting_user=user)
    if renaming and not rename_first:
        tree.rename(node, name, acting_user=user)
