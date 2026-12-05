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
of (a copy or an extraction that failed halfway).
"""

from itertools import batched

from django.db import transaction
from django.db.models.functions import Length

from workspace.core.events import emit

from ..events import FileDeleted
from ..models import File
from ..queries import users_reaching

HARD_DELETE_BATCH_SIZE = 500


def delete_for_good(node, *, acting_user=None):
    """Permanently delete *node* and its subtree, and announce it."""
    uuid = node.pk
    # Read first: the shares that say who reaches it go with it.
    told = users_reaching(node)
    hard_delete_tree(node)
    emit(FileDeleted, {"uuid": uuid}, actor=acting_user, to=told)


def delete_for_good_in_batches(queryset, *, acting_user=None):
    """Permanently delete every row of *queryset*, and announce it.

    One event per outermost row, which speaks for what it held, and only for
    a row that is gone: one that stopped matching *queryset* meanwhile stays.
    """
    outermost = queryset.exclude(parent__in=queryset.values("pk"))
    # Read whole before the first delete: a cursor held open across the write
    # transactions below makes SQLite raise "database is locked".
    told = {
        node.pk: users_reaching(node)
        for node in list(outermost.only("uuid", "owner_id", "group_id"))
    }
    hard_delete_in_batches(queryset)
    left = set(File.objects.filter(pk__in=told).values_list("pk", flat=True))
    for uuid, users in told.items():
        if uuid not in left:
            emit(FileDeleted, {"uuid": uuid}, actor=acting_user, to=users)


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
    # Walks the parent links rather than matching ``path``: two trashed folders
    # can share a path, and a prefix match would take the other one's subtree.
    levels = []
    frontier = [folder.pk]
    while frontier:
        frontier = list(
            File.objects.filter(parent_id__in=frontier).values_list("pk", flat=True)
        )
        levels.append(frontier)
    return [pk for level in reversed(levels) for pk in level]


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
