"""Celery tasks of the app itself: database and storage maintenance,
the subscribers of its events and the instance's own mail."""

import logging
import os
import time
from datetime import timedelta
from importlib import import_module

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from workspace.common.task_priority import (
    BACKGROUND_PRIORITY,
    LOW_PRIORITY,
    NORMAL_PRIORITY,
)
from workspace.core.services.sqlite_maintenance import is_sqlite, run_maintenance

logger = logging.getLogger(__name__)


# LOW rather than BACKGROUND: behind a catch-up backlog the nightly pass would
# start once the backlog drains, possibly in office hours, and every step of
# its incremental vacuum takes the write lock.
@shared_task(
    name="core.db_maintenance", priority=LOW_PRIORITY, bind=True, max_retries=0
)
def db_maintenance(self, integrity_check=False):
    """Run the SQLite pass: optimize, incremental vacuum, WAL checkpoint.

    The weekly beat entry passes integrity_check=True. A full VACUUM is never
    scheduled: see ``core.services.sqlite_maintenance``.
    """
    if not is_sqlite():
        logger.info("Database backend is not SQLite - skipping maintenance.")
        return {"skipped": True, "reason": "not SQLite"}

    t0 = time.monotonic()
    result = run_maintenance(with_integrity_check=integrity_check)
    result["total_ms"] = round((time.monotonic() - t0) * 1000, 1)
    checkpoint = result["wal_checkpoint"]
    logger.info(
        "SQLite maintenance finished in %s ms (statistics of %s tables "
        "refreshed, freed %s pages in %s steps, %s free pages left, "
        "size %s -> %s bytes, WAL %s/%s pages copied)",
        result["total_ms"],
        len(result["analyzed_tables"]),
        result["pages_freed"],
        result["steps"],
        result["freelist_count"],
        result["size_before"],
        result["size_after"],
        checkpoint["pages_checkpointed"],
        checkpoint["pages_written"],
    )
    if not checkpoint["complete"]:
        logger.warning(
            "SQLite WAL checkpoint left pages behind for a reader still open: "
            "the file shrinks at a later checkpoint"
        )
    return result


# Every write refreshes an upload's mtime, so a spool file untouched for this
# long belongs to no request any more.
STALE_UPLOAD_SECONDS = 24 * 3600


@shared_task(name="core.purge_stale_uploads", priority=BACKGROUND_PRIORITY)
def purge_stale_uploads():
    """Delete the upload spool files a killed web worker left behind.

    A request removes its spool file when it ends, but a worker killed
    mid-upload (a deploy, the OOM killer) never gets there, and
    ``FILE_UPLOAD_TEMP_DIR`` sits on the persistent volume, which no restart
    empties. Only Django's own ``tmp*.upload*`` names are touched, in case the
    directory is shared with something else.
    """
    removed = 0
    cutoff = time.time() - STALE_UPLOAD_SECONDS
    try:
        entries = list(os.scandir(settings.FILE_UPLOAD_TEMP_DIR))
    except FileNotFoundError:
        return removed
    for entry in entries:
        if not (entry.name.startswith("tmp") and ".upload" in entry.name):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
            os.remove(entry.path)
        except FileNotFoundError:
            continue  # its request finished in the meantime
        removed += 1
    if removed:
        logger.info("Removed %d stale upload spool files", removed)
    return removed


@shared_task(name="core.purge_expired_sessions", priority=BACKGROUND_PRIORITY)
def purge_expired_sessions():
    """Delete the sessions past their expiry, what ``clearsessions`` does.

    Django never drops an expired session by itself: a database-backed store
    keeps every session that expired instead of being logged out. A cache
    backend expires its own entries and its ``clear_expired()`` does nothing,
    so this runs whatever the engine.
    """
    engine = import_module(settings.SESSION_ENGINE)
    engine.SessionStore.clear_expired()


# Each subscriber is queued at its own priority, which overrides this one.
@shared_task(name="core.run_event_subscriber", priority=NORMAL_PRIORITY)
def run_event_subscriber(name, event):
    """Hand an emitted event to one of its subscribers (off-request)."""
    from workspace.core.events import run_subscriber

    run_subscriber(name, event)


# NORMAL like a notification: the call site that has someone watching (a
# password reset, the admin test mail) passes INTERACTIVE to send_email.
@shared_task(
    name="core.deliver_email",
    priority=NORMAL_PRIORITY,
    bind=True,
    max_retries=None,
)
def deliver_email(self, delivery_id, *, subject, text, html, headers):
    from workspace.core.services.email import (
        MAX_DELIVERY_ATTEMPTS,
        deliver,
        retry_delay,
    )

    retries = self.request.retries
    should_retry = deliver(
        delivery_id,
        subject=subject,
        text=text,
        html=html,
        headers=headers,
        # Run eagerly (development without a broker) there is no worker to
        # come back later: a retry would run inline, inside the request that
        # queued the mail, and raise out of it.
        final_attempt=self.request.is_eager or retries + 1 >= MAX_DELIVERY_ATTEMPTS,
    )
    if should_retry:
        raise self.retry(countdown=retry_delay(retries))


@shared_task(name="core.purge_email_deliveries", priority=BACKGROUND_PRIORITY)
def purge_email_deliveries():
    from workspace.core.services.email import (
        fail_abandoned_deliveries,
        purge_deliveries,
    )

    cutoff = timezone.now() - timedelta(days=settings.EMAIL_DELIVERY_RETENTION_DAYS)
    deleted = purge_deliveries(cutoff)
    logger.info("Purged %s email delivery records", deleted)
    abandoned = fail_abandoned_deliveries()
    if abandoned:
        logger.warning("%s emails were never delivered nor refused", abandoned)
    return deleted
