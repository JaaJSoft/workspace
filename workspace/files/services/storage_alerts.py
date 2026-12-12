"""Warning a bucket's users before its quota starts refusing writes.

A bucket notifies once per threshold of ``THRESHOLDS`` it crosses, and its
``StorageUsage`` row keeps the level it warned of. The level only drops once
usage falls ``REARM_MARGIN`` points below a threshold, so usage hovering
around one does not notify on every write.

``bucket_usage.charge`` hands every bucket it moved to ``check_after_commit``:
the check reads the committed total, never the one of a write that may still
roll back, and runs once per bucket however many rows the transaction wrote.
"""

import logging
import threading
from functools import partial

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils.translation import gettext

from workspace.users.services.settings import in_recipient_languages

from ..models import File, StorageUsage
from .quota import effective_group_quota, effective_quota, usage_percent

THRESHOLDS = (80, 95)
REARM_MARGIN = 5

logger = logging.getLogger(__name__)

_pending = threading.local()


def level_for(used, limit, *, margin=0):
    """The highest threshold *used* reaches, *margin* points early; 0 for none."""
    reached = [t for t in THRESHOLDS if used * 100 >= (t - margin) * limit]
    return max(reached, default=0)


def next_level(used, limit, warned):
    """The level a bucket warned of *warned* is at once it holds *used*.

    Up to the highest threshold reached, or down only past the margin.
    """
    if limit is None:
        return 0
    reached = level_for(used, limit)
    if reached > warned:
        return reached
    return min(warned, level_for(used, limit, margin=REARM_MARGIN))


def check_after_commit(keys):
    """Check the buckets of *keys* once the current transaction commits.

    Each call registers a callback for its own buckets, so a write that
    rolls back takes its buckets with it. The shared set only lets the first
    callback of a commit check a bucket and the ones after it skip it.
    """
    keys = frozenset(keys)
    _pending_buckets().update(keys)
    transaction.on_commit(partial(_check_pending, keys), robust=True)


def _pending_buckets():
    buckets = getattr(_pending, "buckets", None)
    if buckets is None:
        buckets = _pending.buckets = set()
    return buckets


def _check_pending(keys):
    pending = _pending_buckets()
    for key in keys:
        if key not in pending:
            continue
        pending.discard(key)
        try:
            check_bucket(key)
        except Exception:
            logger.exception("Storage alert check failed for bucket %s", key)


def _bucket_filter(owner_id, group_id):
    if group_id is not None:
        return {"group_id": group_id}
    return {"owner_id": owner_id}


def check_bucket(key, *, attempts=3):
    """Move the bucket of *key* to its level, warning its users of a rise."""
    owner_id, group_id = key
    for _ in range(attempts):
        usage = (
            StorageUsage.objects.filter(**_bucket_filter(owner_id, group_id))
            .values("pk", "bytes", "warned_level")
            .first()
        )
        if usage is None:
            return
        if group_id is not None:
            limit = effective_group_quota(group_id)
        else:
            limit = effective_quota(owner_id)
        warned = usage["warned_level"]
        level = next_level(usage["bytes"], limit, warned)
        if level == warned:
            return
        with transaction.atomic():
            # Conditional, so two checks racing on one bucket warn once; the
            # one that loses reads the bucket again.
            moved = StorageUsage.objects.filter(
                pk=usage["pk"], warned_level=warned
            ).update(warned_level=level)
            if moved:
                if level > warned:
                    _warn(
                        owner_id,
                        group_id,
                        used=usage["bytes"],
                        limit=limit,
                        level=level,
                    )
                return


def _warn(owner_id, group_id, *, used, limit, level):
    from workspace.notifications.services.notifications import notify_many

    users = get_user_model().objects.filter(is_active=True)
    if group_id is not None:
        name = Group.objects.filter(pk=group_id).values_list("name", flat=True).first()
        recipients = list(users.filter(groups=group_id))
        root = (
            File.objects.filter(
                group_id=group_id,
                parent__isnull=True,
                node_type=File.NodeType.FOLDER,
                deleted_at__isnull=True,
            )
            .values_list("uuid", flat=True)
            .first()
        )
        url = (
            reverse("files_ui:storage_folder", args=[root])
            if root is not None
            else reverse("files_ui:storage")
        )
    else:
        recipients = list(users.filter(pk=owner_id))
        url = reverse("files_ui:storage")
    percent = usage_percent(used, limit)
    for batch in in_recipient_languages(recipients):
        sizes = {
            "percent": percent,
            "used": filesizeformat(used),
            "limit": filesizeformat(limit),
        }
        if group_id is not None:
            title = gettext('The group folder "%(name)s" is %(percent)d%% full') % {
                **sizes,
                "name": name,
            }
            body = (
                gettext(
                    "%(used)s of %(limit)s used. Free up space or ask an "
                    "administrator to raise the limit before uploads are refused."
                )
                % sizes
            )
        else:
            title = gettext("Your storage is %(percent)d%% full") % sizes
            body = (
                gettext(
                    "%(used)s of %(limit)s used. Free up space or empty the trash "
                    "before uploads are refused."
                )
                % sizes
            )
        notify_many(
            recipients=batch,
            origin="files",
            icon="hard-drive",
            title=title,
            body=body,
            url=url,
            priority="high" if level >= THRESHOLDS[-1] else "normal",
        )
