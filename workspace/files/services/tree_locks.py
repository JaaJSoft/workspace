"""Holding a place in the tree still while a node is written there.

A node's path and the name of its blob derive from the folders above it, and a
rename or a move of any of these rewrites them for every row it finds below.
So whoever adds, renames, moves, trashes or restores a node first locks it
with the folders above it (``lock_in_tree``), and only then reads where things
are (``refresh_place``). A path read before the lock can be the one a rename
has just left, and a row inserted without it is one the rename never saw.
"""

from django.db import connection, transaction
from django.db.models.functions import Length

from ..models import File

# What a rename or a move, of the node or of a folder above it, changes.
_PLACE_COLUMNS = (
    "name",
    "path",
    "content",
    "parent_id",
    "owner_id",
    "group_id",
    "deleted_at",
)


def lock_in_tree(*pks):
    """Lock the nodes *pks* and every folder above them until the commit.

    To call in a transaction. ``None`` (the root) is skipped, and so is a node
    that is gone.

    Everything is locked by one statement, topmost first, so two callers
    never wait for each other. That only holds for a transaction that locks
    no node of the tree before: one that does several operations calls this
    first, with every node they touch.

    SQLite has no row locks and needs none: a transaction holds its write
    lock from the start.
    """
    if not connection.features.has_select_for_update:
        return
    wanted = {pk for pk in pks if pk is not None}
    if not wanted:
        return
    while True:
        savepoint = transaction.savepoint()
        parents = dict(
            File.objects.filter(pk__in=_with_folders_above(wanted))
            # Creating a row that refers to a folder (a share, an event)
            # does not have to wait for this.
            .select_for_update(no_key=True)
            # A folder's path is shorter than those of what it holds.
            .order_by(Length("path"), "pk")
            .values_list("pk", "parent_id")
        )
        # The parent links are read again by the locking statement. One that
        # leads out of the locked rows is a move that committed since the
        # walk: let go, so as not to lock out of order, and walk again.
        if all(pk is None or pk in parents for pk in parents.values()):
            transaction.savepoint_commit(savepoint)
            return
        transaction.savepoint_rollback(savepoint)


def _with_folders_above(pks):
    found = set()
    frontier = set(pks)
    while frontier:
        found |= frontier
        above = File.objects.filter(pk__in=frontier, parent__isnull=False)
        frontier = set(above.values_list("parent_id", flat=True)) - found
    return found


def refresh_place(*nodes):
    """Read again where *nodes* are, under the lock of ``lock_in_tree``.

    The caller loaded them before it: a rename or a move committed in between
    has them, or their blob, somewhere else. A node that is gone is left as it
    is, for the write that follows to find out.
    """
    rows = {
        row["pk"]: row
        for row in File.objects.filter(pk__in=[node.pk for node in nodes]).values(
            "pk", *_PLACE_COLUMNS
        )
    }
    for node in nodes:
        row = rows.get(node.pk)
        if row is None:
            continue
        for column in _PLACE_COLUMNS:
            # Only what changed: assigning a foreign key drops the related
            # object the caller has loaded.
            if getattr(node, column) != row[column]:
                setattr(node, column, row[column])
