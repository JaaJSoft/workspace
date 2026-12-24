"""The trash of a vault: a stamp on the entry, outside its signature.

``deleted_at`` is not in the signed payload, so nothing here is signed and
the server may not re-sign: trashing, restoring and destroying an entry leave
``metadata_sig`` alone.
"""

from datetime import timedelta
from itertools import batched

from django.db import transaction
from django.utils import timezone

from workspace.users.services.settings import get_setting_of_active_users

from ..models import Vault, VaultEntry
from ..user_settings import TRASH_RETENTION_CHOICES

# Entries destroyed per transaction, so a long backlog never holds the
# database's one writer for its whole length.
_PURGE_BATCH = 500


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
    count is what catches an entry restored since it was checked.
    """
    _, per_model = trashed.delete()
    if per_model.get(VaultEntry._meta.label, 0) < at_least:
        raise TrashChanged


def purge_expired():
    """Destroy the entries past the retention their vault's owner chose, and
    answer how many. Whoever chose none keeps their trash."""
    retentions = get_setting_of_active_users("vault", "trash_retention_days")
    return sum(
        _purge_older_than(owner_id, days)
        for owner_id, days in retentions.items()
        if days in TRASH_RETENTION_CHOICES
    )


def _purge_older_than(owner_id, days):
    expired = VaultEntry.objects.filter(
        vault__in=Vault.objects.filter(owner_id=owner_id).order_by(),
        deleted_at__lte=timezone.now() - timedelta(days=days),
    ).order_by()
    purged = 0
    for batch in batched(
        list(expired.values_list("pk", flat=True)), _PURGE_BATCH, strict=False
    ):
        with transaction.atomic():
            # Asked again under a lock: an entry restored since the listing,
            # or trashed anew, is no longer expired.
            held = list(
                expired.filter(pk__in=batch)
                .select_for_update()
                .values_list("pk", flat=True)
            )
            _, per_model = VaultEntry.objects.filter(pk__in=held).delete()
        purged += per_model.get(VaultEntry._meta.label, 0)
    return purged
