"""Where a node's bytes sit on storage, and what moves, copies or drops them.

The storage half of every tree operation. Where the layout mirrors the tree
(``storage_layout``), a row's blob and a folder's directory derive their path
from the node, live or trashed, and follow it: each move is journaled
(``relocations``) from before it touches a blob. Under the opaque layout a
blob stays where it was written and the row is all there is to change, so
the moves below do nothing there.
"""

import logging
import posixpath
from contextlib import suppress

from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import File as DjangoFile
from django.core.files.storage import default_storage
from django.db import transaction

from workspace.common.logging import scrub
from workspace.common.text import caseless

from ..models import File, canonical_name
from ..storage_layout import FILES_ROOT, live_path, mirrors_tree
from . import relocations, trash_paths
from .content_hash import hash_stream

logger = logging.getLogger(__name__)


def node_storage_path(node):
    """Where the tree layout puts *node*'s bytes, trashed or not.

    A trashed node lives under ``trash/`` instead of the live tree; see
    ``trash_paths`` for why and for the layout.
    """
    if node.deleted_at is not None:
        return trash_paths.trashed_storage_path(node)
    return live_path(node)


def current_node_path(node):
    """Where *node*'s bytes sit right now, according to the database."""
    if node.node_type == File.NodeType.FOLDER:
        return node_storage_path(node)
    return node.content.name if node.content else None


def trash_node_path(node):
    """Where *node*'s bytes go once it is trashed in its own right."""
    return posixpath.join(trash_paths.trash_dir(node), node.name)


def reconcile_trashed_children(node, trashed_at):
    """Move out whatever is still trashed inside a node that just came back.

    Restoring a file also restores its ancestors, so the directory that came
    back out of the trash can still hold trashed siblings. Each of those is
    now the outermost trashed node of its chain, so it needs a trash
    directory of its own.

    Only what was trashed with *node* (at *trashed_at*) rode inside its
    directory. A child trashed on its own before already has a directory of
    its own, and its live path may belong to the node that replaced it.
    """
    if node.node_type != File.NodeType.FOLDER or not mirrors_tree():
        return
    still_trashed = (
        File.objects.filter(
            node._descendant_filter(include_self=False), deleted_at=trashed_at
        )
        .select_related("owner", "parent")
        .order_by("path")
    )
    for child in still_trashed:
        if child.parent is not None and child.parent.deleted_at is not None:
            continue  # rides inside its own trashed ancestor
        source = (
            child.content.name
            if child.node_type == File.NodeType.FILE
            else live_path(child)
        )
        move_node_storage(child, source, trash_node_path(child))


def ensure_folder_on_storage(folder):
    """Keep the folder's directory on storage, even while it is empty.

    Only where the layout mirrors the tree: a folder is a row and nothing
    else under the opaque one.
    """
    if mirrors_tree():
        default_storage.make_dir(node_storage_path(folder))


def delete_node_storage(node):
    """Best-effort disk cleanup for a File row about to be deleted.

    Runs from the ``pre_delete`` signal, so it covers instance, queryset and
    cascade deletes alike. Paths are resolved through the same helpers as the
    other storage ops (``node_storage_path``), never rebuilt by hand.
    """
    # A shortcut has nothing on storage. Its live path may well be a
    # directory, though - one nobody registered yet, or that a trashed folder
    # left behind - and removing it as a folder would take that with it.
    if node.node_type == File.NodeType.FILE:
        _delete_file_storage(node)
    elif node.node_type == File.NodeType.FOLDER:
        _delete_folder_storage(node)


def _delete_file_storage(node):
    if node.has_thumbnail:
        from .thumbnails.generation import delete_thumbnail

        delete_thumbnail(node.uuid)

    if not node.content:
        return
    file_path = node.content.name
    if not mirrors_tree():
        drop_blob(file_path)
        return
    try:
        if file_path and default_storage.exists(file_path):
            default_storage.delete(file_path)
            logger.info("Deleted physical file: %s", scrub(file_path))
            try:
                _remove_empty_parents(posixpath.dirname(file_path))
            except OSError as e:
                logger.warning(
                    "Could not remove empty directory for %s: %s",
                    scrub(file_path),
                    scrub(e),
                )
    except Exception as e:
        logger.error("Error deleting physical file %s: %s", scrub(file_path), scrub(e))


# The two storage roots the cleanup climb must never remove.
_STORAGE_ROOTS = (FILES_ROOT, trash_paths.TRASH_ROOT)


def _remove_empty_parents(dir_path):
    """Climb from *dir_path* removing directories as long as they are empty."""
    while dir_path and dir_path not in _STORAGE_ROOTS:
        if not default_storage.remove_dir_if_empty(dir_path):
            break
        logger.info("Deleted empty directory: %s", scrub(dir_path))
        dir_path = posixpath.dirname(dir_path)


def _delete_folder_storage(node):
    # A folder holds nothing of its own under the opaque layout, and the path
    # its name derives may be where a folder renamed since left its blobs.
    if not mirrors_tree():
        return
    try:
        storage_path = node_storage_path(node)
        # Fail closed on '.'/'..' components: they resolve to an ancestor
        # directory, and deleting that prefix would take unrelated data with it.
        # File.save() rejects such names, but a legacy or hand-edited row
        # must not be able to widen the blast radius.
        if any(part in (".", "..") for part in storage_path.split("/")):
            logger.warning(
                "Refusing to remove folder directory with unsafe path: %s",
                scrub(storage_path),
            )
            return
        # The whole prefix, not the directory alone: descendant rows are deleted
        # before the folder in the cascade, but the directory may still hold
        # orphaned entries the DB never knew about.
        if default_storage.delete_prefix(storage_path):
            logger.info("Deleted folder and contents: %s", scrub(storage_path))
    except Exception as e:
        logger.warning("Could not delete folder %s: %s", scrub(node.name), scrub(e))


def _relocate(source, destination):
    """Move *source* to *destination* now; drop the source once committed.

    A backend that moves by copying keeps the source until the rows that
    point at the destination are durable, so a rollback leaves duplicates
    behind, never a row pointing at a blob that is gone. A move that cannot
    complete raises, which takes the caller's row changes down with it.

    The caller claims the rows of every blob it moves before calling this.
    A content write claims its row before it writes a byte, so the claim
    holds it back until the move commits; a write let through mid-copy would
    land on a source after its copy was taken, and go with the source.

    The move is journaled until nothing of it is left to drop: what a worker
    that died, or a transaction that rolled back, leaves on the wrong side is
    settled later (``relocations``).
    """
    entry = relocations.begin(source, destination)
    try:
        relocation = default_storage.relocate(source, destination)
    except BaseException:
        # The move removed its copies as far as it could; an entry whose
        # destination still holds something stays for the settling pass.
        with suppress(OSError, SuspiciousFileOperation):
            if not default_storage.exists(destination):
                relocations.end(entry)
        raise
    transaction.on_commit(lambda: _finish(entry, relocation))


def _finish(entry, relocation):
    if relocation.commit():
        relocations.end(entry)


def _relocate_on_storage(source, destination, *, expect_dir):
    """Move a blob or a directory on storage.

    Returns False when there is nothing to move: an empty folder whose
    directory was never materialised, or a *source* whose kind on disk
    contradicts the row - a file row pointing at what is now a directory,
    which the disk sync runs into when a path flips from one to the other.
    Moving that directory would drag content the row never owned into the
    trash. Raises ``OSError`` when a move was attempted and failed, so the
    caller's transaction rolls back rather than leaving rows pointing at a
    path the bytes never reached.
    """
    is_dir = default_storage.is_dir(source)
    if not is_dir and not default_storage.is_file(source):
        return False
    if is_dir != expect_dir:
        logger.warning(
            "Not moving '%s': it is a %s, the row says %s",
            scrub(source),
            "directory" if is_dir else "file",
            "directory" if expect_dir else "file",
        )
        return False
    _relocate(source, destination)
    return True


def rewrite_descendant_content_names(folder, old_prefix, new_prefix):
    """Repoint every blob that rides inside *folder* at the new prefix.

    Anchored on the folder's actual storage prefix rather than on a path
    segment, so nested same-named folders (or a folder whose name collides
    with an ancestor segment such as the username) are not rewritten in the
    wrong place.
    """
    descendants = (
        File.objects.filter(
            folder._descendant_filter(include_self=False),
            node_type=File.NodeType.FILE,
        )
        .exclude(content="")
        .exclude(content__isnull=True)
    )

    old_prefix = old_prefix.replace("\\", "/")
    new_prefix = new_prefix.replace("\\", "/")

    updated = []
    for child in descendants:
        if not child.content.name:
            continue
        content_name = child.content.name.replace("\\", "/")
        if content_name.startswith(f"{old_prefix}/"):
            child.content.name = new_prefix + content_name[len(old_prefix) :]
            updated.append(child)

    if updated:
        File.objects.bulk_update(updated, ["content"], batch_size=500)


def blob_held_elsewhere(storage, path, node):
    """Whether a row other than *node* keeps its bytes at *path*.

    A backstop, not the lock: the live name constraints keep two files of one
    folder off one path. What they cannot see is a path reached another way -
    two user or group directories that differ only in case on a
    case-insensitive disk, a blob a migration had to leave under an older
    name, a legacy name holding a backslash. The disk is asked first: the
    column is not indexed.
    """
    if not storage.exists(path):
        return False
    return File.objects.filter(content__iexact=path).exclude(pk=node.pk).exists()


def move_node_storage(node, source, destination):
    """Move *node* from *source* to *destination* on storage.

    Rewrites ``content.name`` for the node (or, for a folder, for every blob
    riding inside it) before touching the disk, so the rename is the last
    step: a failure there leaves the surrounding transaction free to roll
    back with nothing moved.

    Nothing moves under the opaque layout: a blob stays under its key
    whatever happens to its node.
    """
    if source == destination or not mirrors_tree():
        return

    is_folder = node.node_type == File.NodeType.FOLDER
    if is_folder:
        rewrite_descendant_content_names(node, source, destination)
    else:
        if not node.content or not node.content.name:
            return
        if blob_held_elsewhere(default_storage, destination, node):
            from .names import NameTaken

            raise NameTaken()
        node.content.name = destination
        File.objects.filter(pk=node.pk).update(content=destination)

    if _relocate_on_storage(source, destination, expect_dir=is_folder):
        logger.info("Moved %s -> %s", scrub(source), scrub(destination))


def drop_blob(name):
    """Delete a blob no row names any more.

    Best effort: one that stays is nobody's, and the orphan sweep takes it
    (``orphan_blobs``).
    """
    try:
        default_storage.delete(name)
    except OSError as exc:
        logger.warning("Could not delete blob %s: %s", scrub(name), scrub(exc))


def drop_blob_on_commit(name):
    """Delete a blob once the transaction that stopped naming it commits.

    A rollback puts the row back on it, and it stays.
    """
    transaction.on_commit(lambda: drop_blob(name))


def unique_copy_name(base_name, node_type, existing_names):
    """Pick a unique name given a set of *existing_names*.

    Caseless, like the name uniqueness rule it exists to satisfy.
    """
    taken = {caseless(name) for name in existing_names}
    if caseless(base_name) not in taken:
        return base_name

    counter = 1
    while True:
        suffix = "Copy" if counter == 1 else f"Copy {counter}"
        parts = base_name.rsplit(".", 1)
        if len(parts) == 2 and node_type != File.NodeType.FOLDER:
            candidate = f"{parts[0]} ({suffix}).{parts[1]}"
        else:
            candidate = f"{base_name} ({suffix})"

        if caseless(candidate) not in taken:
            return candidate
        counter += 1


def copy_node(
    node,
    parent,
    owner,
    _sibling_names=None,
    *,
    name=None,
    checkpoint=None,
    left_out=None,
):
    """Recursively copy a single node, the top one under *name* if given.

    The top-level copy competes for its name with every other writer of
    *parent*; the nodes below it land in a folder that did not exist a moment
    ago, so a name set kept along the way is enough for them.

    *checkpoint* is called with every node once it is copied, and may raise to
    stop there. A copy that stops halfway, for that reason or any other, takes
    back what it had created: half a folder under the name of the whole one is
    worse than no copy.

    The files of a folder the scanning policy blocks are left behind: a copy
    has no verdict of its own, and would come out unblocked. Each is appended
    to *left_out* when a list is given.
    """
    # Imported here because names imports from this module.
    from .hard_delete import hard_delete_tree
    from .names import insert_node, insert_node_keeping_both
    from .scanning.policy import is_blocked, with_scan

    copied = File(
        owner=owner,
        name=canonical_name(name or node.name),
        node_type=node.node_type,
        parent=parent,
        # The blob's path hangs from the node's group, so the group must be set
        # before save().
        group=parent.group if parent is not None else None,
        mime_type=node.mime_type,
        type=node.type,
        category=node.category,
        viewer=node.viewer,
        image_edit=node.image_edit,
        icon=node.icon,
        color=node.color,
        # The same target, under the same rule: the copy grants no more
        # than the shortcut it was made from.
        shortcut_target_id=node.shortcut_target_id,
    )

    def insert(content=None):
        if _sibling_names is None:
            # Folders count as well as files: a copied folder that reuses an
            # existing folder's name would merge the two trees.
            insert_node_keeping_both(copied, content)
        else:
            copied.name = unique_copy_name(
                canonical_name(node.name), node.node_type, _sibling_names
            )
            _sibling_names.add(copied.name)
            insert_node(copied, content)

    if node.node_type == File.NodeType.FILE and node.content:
        # Stream the source blob into a fresh storage path. A django File
        # wrapping the opened source is copied via content.chunks() (64KB)
        # instead of being buffered, and never ends up shared: the FieldFile
        # itself would leave both rows pointing at the same blob.
        #
        # The try/except is intentionally narrow: only the source-open step
        # is what we attribute to "source blob missing". A destination-side
        # OSError raised later (disk full, permission on the destination
        # path, remote storage flake) must propagate without that misleading
        # log line.
        try:
            src = node.content.open("rb")
        except FileNotFoundError, OSError:
            logger.warning(
                "Source blob missing while copying %s",
                scrub(node.content.name),
            )
            raise

        with src:
            copied.size = node.size
            # Same bytes, same digest; only legacy rows without one need
            # the extra read.
            copied.content_hash = node.content_hash or hash_stream(src)
            insert(DjangoFile(src, name=copied.name))
    else:
        insert()

    try:
        if node.node_type == File.NodeType.FOLDER:
            # The folder was just created - no children yet, so start empty.
            child_names = set()
            children = File.objects.filter(parent=node, deleted_at__isnull=True)
            for child in with_scan(children):
                if is_blocked(child):
                    if left_out is not None:
                        left_out.append(child)
                    continue
                copy_node(
                    child,
                    copied,
                    owner,
                    child_names,
                    checkpoint=checkpoint,
                    left_out=left_out,
                )
        if checkpoint is not None:
            checkpoint(copied)
    except Exception:
        # Only the top of the copy cleans up: it holds the whole new subtree.
        if _sibling_names is None:
            hard_delete_tree(copied)
        raise

    return copied
