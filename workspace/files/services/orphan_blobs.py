"""Blobs no row names: what the opaque layout leaves behind, and its sweep.

Under the opaque layout (``storage_layout``) a write stores its bytes before
the row that names them, and the blob a row stops naming is dropped once that
commits. A worker that dies in between, a transaction that rolls back over
bytes already stored, a delete the store refused: each leaves a blob under
``blobs/`` that no row points at. Nothing reads such a key again, so it only
costs space, and a periodic sweep removes it.

A blob is an orphan only once it is old: one stored a moment ago may be
waiting for the row its request is about to write.
"""

import logging
from datetime import timedelta
from itertools import batched

from django.utils import timezone

from workspace.common.logging import scrub

from ..models import File
from ..storage_layout import BLOBS_ROOT

logger = logging.getLogger(__name__)

# Far longer than a request takes to name the bytes it stored.
ORPHAN_AFTER = timedelta(days=1)

# How many keys one query looks up. File.content has no index, so each one
# reads the table once: large enough to keep those few.
_LOOKUP_BATCH = 20_000


def find_orphans(*, older_than=ORPHAN_AFTER, now=None):
    """The blobs under ``blobs/`` last written before *older_than* ago that
    no row names, live or trashed."""
    storage = File._meta.get_field("content").storage
    if not storage.is_dir(BLOBS_ROOT):
        return []
    cutoff = (now or timezone.now()) - older_than
    old = (
        blob.name for blob in storage.iter_blobs(BLOBS_ROOT) if blob.modified < cutoff
    )
    orphans = []
    for names in batched(old, _LOOKUP_BATCH, strict=False):
        named = set(
            File.objects.filter(content__in=names).values_list("content", flat=True)
        )
        orphans.extend(name for name in names if name not in named)
    return orphans


def purge_orphans(*, older_than=ORPHAN_AFTER, now=None):
    """Delete what :func:`find_orphans` finds; return how many went."""
    storage = File._meta.get_field("content").storage
    purged = 0
    for name in find_orphans(older_than=older_than, now=now):
        try:
            storage.delete(name)
        except OSError as exc:
            logger.warning(
                "Could not delete orphan blob %s: %s", scrub(name), scrub(exc)
            )
            continue
        purged += 1
    return purged
