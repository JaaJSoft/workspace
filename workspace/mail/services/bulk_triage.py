"""One change applied to several messages at once.

A selection of the unified inbox spans accounts, and every change goes
through each account's server. So nothing here is all or nothing: each
function answers the messages it changed, and leaves out those the server
refused or that had nowhere to go.
"""

import logging

from django.db import transaction

from workspace.common.logging import scrub

from ..models import MailMessage
from ..queries import canonical_folder, canonical_folder_id
from .counts import refresh_folders_counts_bulk, refresh_labels_for_messages
from .imap_connection import shared_connections
from .triage import (
    archive_message,
    flag_operations,
    mark_not_spam,
    move_to_folder,
    report_spam,
    set_label,
    trash_message,
)

logger = logging.getLogger(__name__)

# Each resolves its own folder per message: every account has its Archive,
# its Spam and its Trash.
FILINGS = {
    "delete": trash_message,
    "archive": archive_message,
    "spam": report_spam,
    "not_spam": mark_not_spam,
}
# The flag a column takes for each value it is given.
FLAGS = {
    ("is_read", True): "read",
    ("is_read", False): "unread",
    ("is_starred", True): "starred",
    ("is_starred", False): "unstarred",
}


def flag_messages(messages, field, value):
    """Give every one of *messages* the flag, here and on its server.

    The rows take it whatever the servers answer, as a single message does:
    the next sync puts back the value of a mailbox that refused. So every
    message comes back.
    """
    from .imap_messages import set_uids_flag
    from .imap_sync import forget_remote_state

    _remote, imap_flag, _field, _value = flag_operations()[FLAGS[field, value]]
    # One STORE per mailbox, not one per message.
    uids_by_mailbox = {}
    for message in messages:
        setattr(message, field, value)
        uids_by_mailbox.setdefault((message.account, message.folder), []).append(
            message.imap_uid
        )
    refused = set()
    with shared_connections():
        for (account, folder), uids in uids_by_mailbox.items():
            try:
                set_uids_flag(account, folder, uids, imap_flag, value)
            except Exception as error:
                refused.add(folder.pk)
                logger.warning(
                    "IMAP flag %s failed for folder %s: %s",
                    scrub(field),
                    scrub(folder.name),
                    scrub(error),
                )
    with transaction.atomic():
        MailMessage.objects.bulk_update(messages, [field])
        forget_remote_state(refused)
        refresh_folders_counts_bulk({message.folder_id for message in messages})
        if field == "is_read":
            refresh_labels_for_messages([message.pk for message in messages])
    return list(messages)


def _each(messages, change, what):
    """Run *change* on each message, one connection per account for the lot.

    Answers the messages it changed and the folders whose counters moved.
    """
    changed = []
    touched = set()
    with shared_connections():
        for message in messages:
            source = message.folder_id
            try:
                # refresh=False: the counters are recomputed once for the lot.
                if not change(message):
                    continue
            except Exception as error:
                logger.warning(
                    "IMAP %s failed for message %s: %s",
                    scrub(what),
                    message.uuid,
                    scrub(error),
                )
                continue
            changed.append(message)
            touched.update({source, message.folder_id})
    return changed, touched


def move_messages(messages, target):
    """Move *messages* into *target*: those of its account, not there yet."""
    target = canonical_folder(target)

    def move(message):
        if message.account_id != target.account_id:
            return False
        # Already in this logical folder: a COPY and an EXPUNGE would be a
        # real round trip for a move the user sees as already done.
        if canonical_folder_id(message.folder) == target.pk:
            return False
        move_to_folder(message, target, refresh=False)
        return True

    moved, touched = _each(messages, move, "move")
    refresh_folders_counts_bulk(touched | {target.pk})
    return moved


def file_messages(messages, filing):
    """File *messages* the way *filing* says: ``delete`` (to the Trash, or for
    good from it), ``archive``, ``spam`` or ``not_spam``."""
    filed, touched = _each(
        messages, lambda message: FILINGS[filing](message, refresh=False), filing
    )
    with transaction.atomic():
        refresh_folders_counts_bulk(touched)
        if filing == "delete":
            refresh_labels_for_messages([message.pk for message in filed])
    return filed


def label_messages(messages, label, attached):
    """Put *label* on *messages*, or take it off: those of its account."""
    return [
        message
        for message in messages
        if message.account_id == label.account_id
        and set_label(message, label, attached)
    ]
