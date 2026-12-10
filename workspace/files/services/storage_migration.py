"""Taking the file tree's blobs to a storage that lays them out otherwise.

A disk mirrors the tree and a bucket keeps each blob under an opaque key
(``storage_layout``), so changing backend is not a copy key for key. Each
file's blob is copied from where its row names it to the key the
destination's layout gives it, then the rows are pointed at those keys. A
bucket never ends up holding a tree path, nor a disk an opaque key.

Nothing here touches the origin: until the rows are repointed the instance
still runs on it, and it stays whole afterwards.
"""

import logging
import posixpath
from dataclasses import dataclass, field
from itertools import batched

from workspace.common.logging import scrub
from workspace.common.storage.backend import is_current_copy

from ..models import File
from ..storage_layout import BLOBS_ROOT, FILES_ROOT, is_opaque, live_path
from . import trash_paths

logger = logging.getLogger(__name__)

# Where the tree layout keeps blobs. A disk must hold nothing there that the
# rows do not name: the sync adopts what it finds.
_TREE_ROOTS = (FILES_ROOT, trash_paths.TRASH_ROOT)
_ROOTS = (*_TREE_ROOTS, BLOBS_ROOT)

_BATCH = 2000


@dataclass
class TreeCopy:
    """What copying the file tree's blobs did, and what stands in its way."""

    copied: int = 0
    size: int = 0
    skipped: int = 0
    # Rows whose blob neither side holds: there was nothing to copy.
    missing: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    # Blobs the destination's tree already held that no row will name.
    strays: list = field(default_factory=list)


class _Places:
    """Where the layout of a destination puts each node."""

    def __init__(self, destination):
        self.mirrored = destination.moves_by_rename()
        self._trashed_folders = {}
        if self.mirrored:
            trashed = File.objects.filter(
                node_type=File.NodeType.FOLDER, deleted_at__isnull=False
            )
            self._trashed_folders = {
                folder.pk: folder for folder in trashed.select_related("owner")
            }

    def of(self, node):
        if self.mirrored:
            return self._in_the_tree(node)
        name = node.content.name
        # Already a key of that layout: a row repointed by an earlier run and
        # written since names a key of its own.
        return name if is_opaque(name) else posixpath.join(BLOBS_ROOT, str(node.pk))

    def _in_the_tree(self, node):
        if node.deleted_at is None:
            return live_path(node)
        # A node sits in the trash directory of what it was trashed with:
        # the highest folder above it trashed at the same instant. One
        # trashed before its folder was has a directory of its own.
        root = node
        while (
            parent := self._trashed_folders.get(root.parent_id)
        ) is not None and parent.deleted_at == node.deleted_at:
            root = parent
        return trash_paths.trashed_storage_path(node, root)


def _held(storage):
    """Every blob *storage* holds for the file tree, by name."""
    return {
        blob.name: blob
        for root in _ROOTS
        if storage.is_dir(root)
        for blob in storage.iter_blobs(root)
    }


def copy_tree(origin, destination, *, dry_run=False):
    """Copy each file's blob from *origin* to its key in *destination*'s layout.

    A blob already there, as large and copied after its source last changed,
    is skipped, so a run can be repeated to catch up. On a destination that
    mirrors the tree each folder also gets its directory.
    """
    places = _Places(destination)
    sources, there = _held(origin), _held(destination)
    result, targets = TreeCopy(), set()
    nodes = File.objects.select_related("owner").order_by("path")
    for node in nodes.iterator(chunk_size=_BATCH):
        if node.node_type == File.NodeType.FOLDER:
            if places.mirrored and not dry_run:
                destination.make_dir(places.of(node))
            continue
        if not node.content:
            continue
        source, target = node.content.name, places.of(node)
        targets.add(target)
        blob = sources.get(source)
        if blob is None:
            # Not on the origin: either the row already names the copy an
            # earlier run made, or its blob is gone from both sides.
            if target not in there:
                result.missing.append(f"{node.pk} {source}")
            continue
        if is_current_copy(there.get(target), blob):
            result.skipped += 1
            continue
        if not dry_run:
            try:
                with origin.open(source, "rb") as handle:
                    destination.replace(target, handle)
            except OSError as exc:
                logger.warning("Could not copy %s: %s", scrub(source), scrub(exc))
                result.failed.append(f"{node.pk} {source}")
                continue
        result.copied += 1
        result.size += blob.size
    if places.mirrored:
        result.strays = sorted(
            name
            for name in there
            if name not in targets
            and name.startswith(tuple(f"{r}/" for r in _TREE_ROOTS))
        )
    return result


def repoint(destination):
    """Point every file's row at its blob's key in *destination*'s layout.

    The other half of a change of backend, for once the blobs are copied and
    nothing runs on the origin any more: from here on the rows name keys only
    *destination* holds. Returns how many rows changed.
    """
    places = _Places(destination)
    # Read whole: a cursor held open across the writes locks SQLite.
    pks = list(File.objects.with_blob().order_by().values_list("pk", flat=True))
    changed = 0
    for batch in batched(pks, _BATCH, strict=False):
        moved = []
        for node in File.objects.filter(pk__in=batch).select_related("owner"):
            target = places.of(node)
            if node.content.name != target:
                node.content = target
                moved.append(node)
        File.objects.bulk_update(moved, ["content"])
        changed += len(moved)
    return changed
