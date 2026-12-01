"""The trash of a vault: a stamp on the entry, outside its signature.

``deleted_at`` is not in the signed payload, so nothing here is signed and
the server may not re-sign: trashing, restoring and destroying an entry leave
``metadata_sig`` alone.
"""

from django.utils import timezone

from ..models import VaultEntry


class TrashChanged(Exception):
    """An entry left the trash before it could be destroyed."""


def trash(entry_ids):
    """Stamp the live entries among *entry_ids*, and answer how many.

    Conditional, so an entry keeps the moment it first went to the trash
    whoever trashes it again.
    """
    now = timezone.now()
    return VaultEntry.objects.filter(pk__in=entry_ids, deleted_at__isnull=True).update(
        deleted_at=now, updated_at=now
    )


def restore(entry_ids):
    """Take the trashed entries among *entry_ids* back out, and answer how many."""
    return VaultEntry.objects.filter(pk__in=entry_ids, deleted_at__isnull=False).update(
        deleted_at=None, updated_at=timezone.now()
    )


def destroy(trashed, at_least):
    """Delete the entries of *trashed* for good, *at_least* of them.

    Called inside the caller's transaction. A queryset delete on a model with
    cascades names primary keys and cannot carry ``deleted_at`` itself, so the
    count is what catches an entry restored since it was checked. More than
    asked is fine: an entry trashed while a whole trash is emptied goes too.
    """
    _, per_model = trashed.delete()
    if per_model.get(VaultEntry._meta.label, 0) < at_least:
        raise TrashChanged
