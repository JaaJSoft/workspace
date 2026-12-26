"""Permanent deletion of File rows in bounded batches.

``File`` has ``pre_delete`` receivers (storage cleanup, search unindexing), so
Django cannot fast-delete it: the collector loads every row it is asked to
delete, every descendant the ``parent`` cascade reaches, and their related
rows, before issuing a single ``DELETE``. Deleting a whole tree in one call
therefore holds the whole tree in memory.

Deleting the deepest rows first keeps each call small: by the time a folder
comes up, its children are already gone and the cascade has nothing left to
pull in. Only primary keys are held for the whole tree.

``delete_for_good`` and ``delete_for_good_in_batches`` are what a deletion
someone or something decided calls: they announce it. ``hard_delete_tree`` and
``hard_delete_in_batches`` only delete, for taking back rows nobody was told
of (a copy that failed halfway). A caller with a way of its own to delete rows
that were announced (an extraction taken back) wraps it in
``announcing_deletion``.
"""

import logging
from itertools import batched

from django.db import transaction
from django.db.models.functions import Length

from workspace.core.events import emit

from ..events import FileDeleted
from ..models import File
from ..queries import tree_readers, users_reaching

logger = logging.getLogger(__name__)

HARD_DELETE_BATCH_SIZE = 500


def delete_for_good(node, *, acting_user=None):
    """Permanently delete *node* and its subtree, and announce it."""
    below = []
    if node.node_type == File.NodeType.FOLDER:
        below = _descendants_by_level(node)
    parents = {node.pk: node.parent_id}
    parents.update(pair for level in below for pair in level)
    deepest_first = [pk for level in reversed(below) for pk, _ in level]

    def delete():
        _delete_pks_in_batches(deepest_first)
        # Through the instance, so the caller's object ends up like any
        # deleted one.
        node.delete()

    announcing_deletion(parents, delete, acting_user)


def delete_for_good_in_batches(queryset, *, acting_user=None):
    """Permanently delete every row of *queryset*, and announce it.

    A row that stopped matching *queryset* meanwhile stays, and is not
    announced.
    """
    parents = dict(queryset.order_by().values_list("pk", "parent_id"))
    # What the rows hold goes with them (the parent link cascades), whether
    # *queryset* names it or not: an admin deleting one folder names only it.
    frontier = list(parents)
    while frontier:
        below = list(
            File.objects.filter(parent_id__in=frontier)
            .exclude(pk__in=list(parents))
            .values_list("pk", "parent_id")
        )
        parents.update(below)
        frontier = [pk for pk, _ in below]
    announcing_deletion(parents, lambda: hard_delete_in_batches(queryset), acting_user)


def announcing_deletion(parents, delete, acting_user):
    """Run *delete* on the rows of *parents*, and announce what is gone.

    *parents* maps the pk of every row about to go to its parent's. A row
    *delete* leaves in place is not announced.

    Also when it fails: a batch that committed before the failure took its
    rows away, and nobody would ever be told. Inside a transaction that then
    rolls back, the announcements go with it.
    """
    leaving = _Leaving(parents)
    try:
        delete()
    finally:
        # Failing to announce must change nothing of what the deletion
        # answers: not hide the error it raised, not turn one that went
        # through into a failure.
        try:
            leaving.announce(acting_user)
        except Exception:
            logger.exception("Could not announce a deletion")


class _Leaving:
    """What a deletion is about to remove, and who is told of each part.

    Read before the delete: the shares that say who reaches a row go with it.

    One event per outermost row, which speaks for what it held to the people
    who reach it. Access is per node, so someone may reach a file inside a
    folder they do not see: they are told of that file. A shortcut elsewhere
    to a row that goes is deleted with it, and has its own readers.
    """

    def __init__(self, parents):
        # pk -> parent pk, of every row about to go.
        self.parents = parents
        outermost = list(
            File.objects.filter(
                pk__in=[pk for pk, parent in parents.items() if parent not in parents]
            ).only("uuid", "owner_id", "group_id")
        )
        self.reaching = {row.pk: users_reaching(row) for row in outermost}
        # Who reaches all that an outermost row holds, where a share on the
        # row reaches the row alone.
        self.tree = {row.pk: tree_readers(row) for row in outermost}
        self.shared = _reaching(
            File.objects.filter(pk__in=list(parents), shares__isnull=False)
            .exclude(pk__in=list(self.reaching))
            .distinct()
        )
        self.shortcuts = _reaching(
            File.objects.filter(shortcut_target__in=list(parents)).exclude(
                pk__in=list(parents)
            )
        )

    def _outermost(self, pk):
        while self.parents.get(pk) in self.parents:
            pk = self.parents[pk]
        return pk

    def announce(self, acting_user):
        watched = [*self.parents, *self.shortcuts]
        left = set(File.objects.filter(pk__in=watched).values_list("pk", flat=True))
        for pk, parent in self.parents.items():
            if pk in left:
                continue
            self._tell(pk, self._told_of(pk, parent, left), acting_user)
        for pk, users in self.shortcuts.items():
            if pk not in left:
                self._tell(pk, users, acting_user)

    def _told_of(self, pk, parent, left):
        if parent not in self.parents:
            return self.reaching.get(pk, set())
        outermost = self._outermost(pk)
        own = self.shared.get(pk, set())
        if parent not in left:
            # Its folder went too and speaks for it, to who reaches the folder.
            return own - self.reaching.get(outermost, set())
        # Its folder stays: it speaks for itself, to who reaches it. Never to
        # someone the folder alone is shared with, who does not see inside.
        return own | self.tree.get(outermost, set())

    @staticmethod
    def _tell(pk, users, acting_user):
        if users:
            emit(FileDeleted, {"uuid": pk}, actor=acting_user, to=users)


def _reaching(queryset):
    """``{pk: ids of the users reaching it}`` for the rows of *queryset*."""
    # Read whole: a cursor held open across the write transactions of a
    # deletion makes SQLite raise "database is locked".
    rows = list(queryset.only("uuid", "owner_id", "group_id"))
    return {row.pk: users_reaching(row) for row in rows}


def hard_delete_in_batches(queryset):
    """Permanently delete every row of *queryset*, deepest first.

    Each batch re-checks *queryset*'s filter under a row lock before deleting,
    so a row that stopped matching since the keys were read (a file restored
    while the trash is being purged) is left alone.
    """
    # A descendant's path extends its ancestor's, so it is strictly longer.
    pks = queryset.order_by(Length("path").desc()).values_list("pk", flat=True)
    _delete_pks_in_batches(list(pks), still_matching=queryset)


def hard_delete_tree(node):
    """Permanently delete *node* and its subtree."""
    if node.node_type == File.NodeType.FOLDER:
        _delete_pks_in_batches(_descendant_pks_deepest_first(node))
    # Through the instance, so the caller's object ends up like any deleted one.
    node.delete()


def _descendant_pks_deepest_first(folder):
    return [pk for level in reversed(_descendants_by_level(folder)) for pk, _ in level]


def _descendants_by_level(folder):
    """``[(pk, parent pk)]`` of what *folder* holds, one list per level down."""
    # Walks the parent links rather than matching ``path``: two trashed folders
    # can share a path, and a prefix match would take the other one's subtree.
    levels = []
    frontier = [folder.pk]
    while frontier:
        level = list(
            File.objects.filter(parent_id__in=frontier).values_list("pk", "parent_id")
        )
        frontier = [pk for pk, _ in level]
        levels.append(level)
    return levels


def _delete_pks_in_batches(pks, still_matching=None):
    for batch in batched(pks, HARD_DELETE_BATCH_SIZE, strict=False):
        with transaction.atomic():
            if still_matching is not None:
                # Lock, then re-check in a statement of its own: a check in the
                # locking statement reads its snapshot, from before a restore
                # that committed while it waited for the lock.
                list(
                    File.objects.filter(pk__in=batch)
                    .select_for_update()
                    .values_list("pk", flat=True)
                )
                batch = list(
                    still_matching.filter(pk__in=batch)
                    .order_by()
                    .values_list("pk", flat=True)
                )
            # The storage cleanup receiver reads owner.username on every row.
            File.objects.filter(pk__in=batch).select_related("owner").delete()
