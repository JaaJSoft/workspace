"""How many messages each account exchanged with each address.

The counts live in ``MailCorrespondent``, recounted from the stored messages
whole rather than kept up by every path that adds, moves or drops a message:
a message travels between folders, comes back under a new UID and lands in
several folders at once (a Gmail label), and only a recount sees each one
once. The sync and the deletions made here queue a recount when messages
arrive or leave, and a nightly pass catches what slipped past them.
"""

import logging
from collections import Counter, defaultdict

from django.core.cache import cache
from django.db import transaction

from workspace.common.logging import scrub
from workspace.common.task_locks import task_lock

from ..models import MailCorrespondent, MailFolder, MailMessage
from ..queries import user_correspondents
from .addresses import FROM_EMAIL_MAX_LENGTH, FROM_NAME_MAX_LENGTH

logger = logging.getLogger(__name__)

# Neither holds a message exchanged with anyone: spam is what the server
# rejected, a draft was never sent.
UNEXCHANGED_FOLDER_TYPES = (MailFolder.FolderType.SPAM, MailFolder.FolderType.DRAFTS)

# Seconds a queued recount waits, taking every change that arrives meanwhile.
RECOUNT_DELAY = 60

# Longer than any recount, so only a worker killed mid-run lets it expire.
RECOUNT_LOCK_TIMEOUT = 15 * 60

_ROWS_PER_FETCH = 2000


def _queued_key(account_pk):
    return f"mail:correspondents:queued:{account_pk}"


def _addresses(from_email, from_name, *recipient_lists):
    """``{email: name}`` of everyone on a message, each address once."""
    found = {}
    entries = [{"email": from_email, "name": from_name}]
    for recipients in recipient_lists:
        if isinstance(recipients, list):
            entries.extend(e for e in recipients if isinstance(e, dict))
    for entry in entries:
        email = str(entry.get("email") or "").strip().lower()
        if not email or len(email) > FROM_EMAIL_MAX_LENGTH:
            continue
        name = str(entry.get("name") or "").strip()[:FROM_NAME_MAX_LENGTH]
        if not found.get(email):
            found[email] = name
    return found


def count_correspondents(account):
    """Recount *account*'s correspondents from its live messages.

    A message stored in several folders is counted once, by its Message-ID,
    for everyone any of its copies names: the delivered copy of a message
    sent to oneself has lost the Bcc that the Sent copy still carries.
    The account's own address is nobody it exchanges messages with.
    """
    own = account.email.strip().lower()
    counts = Counter()
    names = defaultdict(Counter)
    last_at = {}
    counted_by_message = defaultdict(set)
    rows = (
        # A draft moved out of Drafts keeps its flag: it was still never sent.
        MailMessage.objects.filter(
            account=account, deleted_at__isnull=True, is_draft=False
        )
        .exclude(folder__folder_type__in=UNEXCHANGED_FOLDER_TYPES)
        .values_list(
            "message_id",
            "date",
            "from_email",
            "from_name",
            "to_addresses",
            "cc_addresses",
            "bcc_addresses",
        )
        .iterator(chunk_size=_ROWS_PER_FETCH)
    )
    for message_id, date, from_email, from_name, *recipients in rows:
        counted = counted_by_message[message_id] if message_id else set()
        for email, name in _addresses(from_email, from_name, *recipients).items():
            if email == own or email in counted:
                continue
            counted.add(email)
            counts[email] += 1
            if name:
                names[email][name] += 1
            if date is not None and (email not in last_at or date > last_at[email]):
                last_at[email] = date

    correspondents = [
        MailCorrespondent(
            account=account,
            email=email,
            name=names[email].most_common(1)[0][0] if names[email] else "",
            message_count=count,
            last_message_at=last_at.get(email),
        )
        for email, count in counts.items()
    ]
    with transaction.atomic():
        MailCorrespondent.objects.filter(account=account).delete()
        MailCorrespondent.objects.bulk_create(correspondents, batch_size=500)
    return len(correspondents)


def recount_correspondents(account):
    """Recount *account*, or queue the recount when one is already running.

    Two overlapping recounts would let the one that scanned first store its
    older counts over the other's, so the second waits its turn. Returns the
    number of correspondents, None when queued.
    """
    lock = f"mail:correspondents:counting:{account.pk}"
    with task_lock(lock, RECOUNT_LOCK_TIMEOUT) as acquired:
        if not acquired:
            queue_correspondent_count(account)
            return None
        return count_correspondents(account)


def queue_correspondent_count(account):
    """Recount *account*'s correspondents shortly, once for every change
    that comes in by then."""
    from workspace.mail.tasks import count_account_correspondents

    if not cache.add(_queued_key(account.pk), True, RECOUNT_DELAY):
        return
    transaction.on_commit(
        lambda: count_account_correspondents.apply_async(
            args=[str(account.pk)], countdown=RECOUNT_DELAY
        )
    )


def queue_count_after_change(account, folder):
    """Queue a recount of *account* after messages arrived in or left its
    *folder*. Never breaks the change it follows."""
    if folder.folder_type in UNEXCHANGED_FOLDER_TYPES:
        return
    try:
        queue_correspondent_count(account)
    except Exception:
        logger.exception(
            "Failed to queue a correspondent count for %s", scrub(folder.name)
        )


def correspondent_counts(user, addresses):
    """``{address: messages}`` the user's accounts exchanged with each of
    *addresses* (lowercase), added up over the accounts."""
    counts = Counter()
    rows = user_correspondents(user).filter(email__in=list(addresses)).order_by()
    for email, count in rows.values_list("email", "message_count"):
        counts[email] += count
    return counts
