"""Celery tasks for mail synchronization."""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from workspace.common.celery_claim import cas_finalize, dispatch_due
from workspace.common.logging import scrub
from workspace.common.task_priority import (
    BACKGROUND_PRIORITY,
    INTERACTIVE_PRIORITY,
    LOW_PRIORITY,
    NORMAL_PRIORITY,
)

logger = logging.getLogger(__name__)


def _sync_interval():
    return getattr(settings, "MAIL_SYNC_INTERVAL", 300)


def _due_threshold():
    """Accounts not synced since this instant are due for another pass."""
    return timezone.now() - timedelta(seconds=_sync_interval())


def _lock_horizon_seconds():
    """Self-healing window shared by the claim and the in-flight lock.

    Both are recoveries from a worker that stopped existing rather than
    finishing, and both fail in the same direction (the account does not sync
    until the window elapses), so they get one number rather than two knobs
    to keep consistent.

    For the **claim** it has to cover enqueue-to-finalise (broker latency plus
    queue wait), not the sync itself, since the worker finalises before it
    connects. For the **lock** it has to cover a whole sync, but overshooting
    a long one only degrades to the duplicate IMAP pass this guard exists to
    avoid, whereas overshooting on the recovery side means real silence.

    The shared 1h default in ``celery_claim`` is sized for a 900s cadence;
    against this module's 300s it would turn a dropped message into an hour of
    silence, so scale to the interval instead.
    """
    return _sync_interval() * 4


def _lock_horizon():
    return timedelta(seconds=_lock_horizon_seconds())


@shared_task(
    name="mail.sync_all_accounts", priority=NORMAL_PRIORITY, bind=True, max_retries=0
)
def sync_all_accounts(self):
    """Dispatch a sync task for every active account that is due.

    Each account's IMAP pass is network-bound and can take seconds to
    minutes. Running them all inline in this task serialized every account
    behind the slowest one and, once the total exceeded the beat period,
    let successive ticks stack duplicate work on the broker.

    Rows are CAS-claimed by advancing ``last_sync_at`` past the due
    threshold (see :mod:`workspace.common.celery_claim`), so only the
    dispatcher whose UPDATE affected a row enqueues its worker. Concurrent
    dispatcher runs race on the same predicate and the database guarantees
    exactly one winner per account.

    The claim does not track in-flight syncs: the worker finalises before
    connecting, so a pass outliving ``MAIL_SYNC_INTERVAL`` can still be
    enqueued a second time. Dropping that duplicate is the worker's job (it
    holds a lock for the duration of the sync), not the dispatcher's, so this
    task can stay a cheap dispatch loop and does not need to reason about
    which syncs are still running.
    """
    from workspace.mail.models import MailAccount

    threshold = _due_threshold()
    due = MailAccount.objects.filter(
        Q(last_sync_at__lt=threshold) | Q(last_sync_at__isnull=True),
        is_active=True,
    ).only("pk", "last_sync_at")
    outcome = dispatch_due(
        due,
        sync_single_account,
        claim_field="last_sync_at",
        extra_where={"is_active": True},
        lock_horizon=_lock_horizon(),
        label="mail sync",
        log=logger,
    )
    logger.info(
        "Mail sync dispatched: %d account(s), %d already claimed",
        outcome.dispatched,
        outcome.already_claimed,
    )
    return outcome.as_dict()


@shared_task(
    name="mail.sync_account", priority=NORMAL_PRIORITY, bind=True, max_retries=0
)
def sync_single_account(self, account_uuid, claim_token=None):
    """Sync a single mail account.

    Two guards, covering two different races, neither sufficient alone:

    - The **lock** covers a *different* token: a second dispatcher legitimately
      claimed the account because the first pass outlived the interval. The
      claim cannot see that, because the worker finalises before it connects,
      so ``last_sync_at`` records the sync's start and says nothing about
      whether it is still running.
    - The **CAS** covers the *same* token redelivered by Celery (worker killed
      before its ack). The lock cannot see that either: the redelivery may
      arrive long after the original released.

    Both exit before opening a connection, which is the point - the cost being
    avoided is a duplicate IMAP pass, not a duplicate row.

    ``claim_token`` is the value the dispatcher CAS-wrote into
    ``last_sync_at``. Calls without a token skip the CAS: there is no
    dispatcher window to pin against, and the caller is asserting it does not
    need the protection. They still take the lock: the UI's "sync now"
    (``MailAccountSyncView``) comes through here without a token, so it never
    overlaps a background pass - it is skipped, and the running pass is the
    one the UI waits for.
    """
    from workspace.common.task_locks import task_lock
    from workspace.mail.models import MailAccount
    from workspace.mail.services.imap_sync import sync_account

    try:
        # select_related('owner'): the sync path reads account.owner to gate
        # the per-user AI classify/extract features once new messages land.
        account = MailAccount.objects.select_related("owner").get(
            uuid=account_uuid, is_active=True
        )
    except MailAccount.DoesNotExist:
        logger.warning("Account %s not found or inactive", scrub(str(account_uuid)))
        return {"status": "not_found"}

    with task_lock(f"mail:sync:account:{account.pk}", _lock_horizon_seconds()) as held:
        if not held:
            logger.info(
                "Mail sync skipped (already running): account=%s",
                scrub(str(account.pk)),
            )
            return {"status": "skipped", "reason": "already_running"}

        if claim_token and not cas_finalize(
            MailAccount,
            account.pk,
            claim_field="last_sync_at",
            claim_token=claim_token,
            updates={"last_sync_at": timezone.now()},
            extra_where={"is_active": True},
        ):
            logger.info(
                "Mail sync skipped (claimed by another worker): account=%s",
                scrub(str(account.pk)),
            )
            return {"status": "skipped", "reason": "already_claimed"}
        if claim_token:
            account.refresh_from_db(fields=["last_sync_at"])

        try:
            sync_account(account)
            return {"status": "ok", "email": account.email}
        except Exception as e:
            logger.exception("Failed to sync account %s", scrub(account.email))
            account.last_sync_error = str(e)
            account.save(update_fields=["last_sync_error", "updated_at"])
            return {"status": "error", "error": str(e)}


@shared_task(name="mail.sync_folder", priority=INTERACTIVE_PRIORITY, max_retries=0)
def sync_folder(folder_uuid):
    """Sync the messages of one folder, e.g. Sent right after a message went out.

    Takes no account lock: an overlapping account pass is absorbed by
    ``UniqueConstraint(folder, imap_uid)``, and a folder pass is short enough
    that waiting behind a whole account sync would cost more than it saves.
    """
    from workspace.mail.models import MailFolder
    from workspace.mail.services.imap_sync import sync_folder_messages

    try:
        folder = MailFolder.objects.select_related("account", "account__owner").get(
            uuid=folder_uuid, account__is_active=True
        )
    except MailFolder.DoesNotExist:
        logger.warning("Folder %s not found or inactive", scrub(str(folder_uuid)))
        return {"status": "not_found"}

    try:
        sync_folder_messages(folder.account, folder)
    except Exception as e:
        logger.warning(
            "Failed to sync folder %s for %s: %s",
            scrub(folder.name),
            scrub(folder.account.email),
            scrub(str(e)),
        )
        return {"status": "error", "error": str(e)}
    return {"status": "ok"}


# A flush is killed past DRAFT_TIME_LIMIT, so the lock outlives every run
# that could still write to the server.
DRAFT_TIME_LIMIT = 300
DRAFT_LOCK_SECONDS = DRAFT_TIME_LIMIT + 60

# A draft row nobody saved for this long is left behind: its composer was
# closed, and reopening the stored copy takes it over again.
DRAFT_RETENTION_DAYS = 30


@shared_task(
    name="mail.flush_draft",
    priority=INTERACTIVE_PRIORITY,
    max_retries=0,
    soft_time_limit=DRAFT_TIME_LIMIT - 30,
    time_limit=DRAFT_TIME_LIMIT,
)
def flush_draft(draft_uuid):
    """Store the newest version of a draft on the server, or remove a
    discarded one.

    One run per draft at a time: two saves stored side by side could leave
    the older one as the copy that stays. A run that finds the lock taken
    leaves, and the holder looks again once it lets go. A holder that dies
    first leaves it to `retry_drafts`.
    """
    from workspace.common.task_locks import task_lock
    from workspace.mail.services import drafts

    with task_lock(f"mail:draft:{draft_uuid}", DRAFT_LOCK_SECONDS) as held:
        if not held:
            return {"status": "skipped", "reason": "already_running"}
        handled = drafts.flush_draft(draft_uuid)
    if handled is None:
        return {"status": "not_found"}
    if drafts.has_unflushed(draft_uuid, handled):
        flush_draft.delay(draft_uuid)
    return {"status": "ok", "revision": handled}


@shared_task(name="mail.retry_drafts", priority=LOW_PRIORITY, max_retries=0)
def retry_drafts():
    """Queue again the draft saves and removals no run is doing."""
    from workspace.mail.services.drafts import retry_unflushed

    return {"status": "ok", "queued": retry_unflushed()}


@shared_task(name="mail.prune_drafts", priority=BACKGROUND_PRIORITY, max_retries=0)
def prune_drafts():
    """Drop the draft rows nobody saved for `DRAFT_RETENTION_DAYS`. Their
    copies stay in the Drafts folder."""
    from workspace.mail.models import MailDraft

    cutoff = timezone.now() - timedelta(days=DRAFT_RETENTION_DAYS)
    deleted, _ = MailDraft.objects.filter(updated_at__lt=cutoff).delete()
    return {"status": "ok", "deleted": deleted}


@shared_task(name="mail.backfill_ai", priority=BACKGROUND_PRIORITY, ignore_result=True)
def backfill_ai():
    """Hand to the AI the mail first syncs imported, in each owner's night."""
    from workspace.mail.services.ai_backfill import backfill_due_folders

    return backfill_due_folders()


@shared_task(name="mail.count_correspondents", priority=LOW_PRIORITY, max_retries=0)
def count_account_correspondents(account_uuid):
    """Recount the addresses one account exchanged messages with."""
    from workspace.mail.models import MailAccount
    from workspace.mail.services.correspondents import recount_correspondents

    account = MailAccount.objects.filter(uuid=account_uuid).first()
    if account is None:
        return {"status": "not_found"}
    counted = recount_correspondents(account)
    if counted is None:
        return {"status": "queued"}
    return {"status": "ok", "correspondents": counted}


@shared_task(
    name="mail.count_all_correspondents", priority=BACKGROUND_PRIORITY, max_retries=0
)
def count_all_correspondents():
    """Recount every active account: what no sync queued a recount for (a
    folder deleted on the server, the accounts synced before counts existed).

    An inactive one keeps its messages and gets no new ones: it is only
    recounted while it has no counts at all."""
    from django.db.models import Exists, OuterRef, Q

    from workspace.mail.models import MailAccount, MailCorrespondent

    counted = Exists(MailCorrespondent.objects.filter(account=OuterRef("pk")))
    accounts = MailAccount.objects.filter(Q(is_active=True) | ~counted).values_list(
        "uuid", flat=True
    )
    for account_uuid in accounts:
        count_account_correspondents.apply_async(
            args=[str(account_uuid)], priority=BACKGROUND_PRIORITY
        )
