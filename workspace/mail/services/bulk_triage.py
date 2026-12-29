"""One change applied to several messages at once.

A selection of the unified inbox spans accounts, and every change goes
through each account's server. So nothing here is all or nothing: each
function answers an `Outcome`, the messages it changed and those a server
refused. A message that had nowhere to go (archived already, of another
account than the folder) is in neither.
"""

import logging
from collections import defaultdict
from typing import NamedTuple

from django.db import DatabaseError, transaction

from workspace.common.logging import scrub

from ..models import MailMessage, MailMessageLabel
from ..queries import canonical_folder, canonical_folder_id
from .counts import (
    refresh_folders_counts_bulk,
    refresh_label_counts,
    refresh_labels_for_messages,
)
from .imap_connection import shared_connections
from .notifications import settle_message_notifications
from .triage import (
    SpecialFolders,
    archive_message,
    flag_operations,
    mark_not_spam,
    move_to_folder,
    report_spam,
    trash_message,
)

logger = logging.getLogger(__name__)

# Each resolves its own folder per message: every account has its Archive and
# its Spam.
FILINGS = {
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


class Outcome(NamedTuple):
    changed: list
    refused: list


def flag_messages(messages, field, value):
    """Give every one of *messages* the flag, here and on its server.

    The rows take it whatever the servers answer, as a single message does:
    the next sync puts back the value of a mailbox that refused. Its messages
    are answered as refused all the same, so the caller can say so.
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
    refusing = set()
    with shared_connections():
        for (account, folder), uids in uids_by_mailbox.items():
            try:
                set_uids_flag(account, folder, uids, imap_flag, value)
            except Exception as error:
                refusing.add(folder.pk)
                logger.warning(
                    "IMAP flag %s failed for folder %s: %s",
                    scrub(field),
                    scrub(folder.name),
                    scrub(error),
                )
    with transaction.atomic():
        MailMessage.objects.bulk_update(messages, [field])
        forget_remote_state(refusing)
        refresh_folders_counts_bulk({message.folder_id for message in messages})
        if field == "is_read":
            refresh_labels_for_messages([message.pk for message in messages])
    return Outcome(
        changed=[m for m in messages if m.folder_id not in refusing],
        refused=[m for m in messages if m.folder_id in refusing],
    )


def _each(messages, change, what, settle):
    """Run *change* on each message, one connection per account for the lot,
    then *settle* the messages changed and the folders whose counters moved.

    Only the server's failures are refusals. A local database error is
    raised: the server may have moved the message already. What changed
    before it is settled all the same.
    """
    changed = []
    refused = []
    touched = set()
    try:
        with shared_connections():
            for message in messages:
                source = message.folder_id
                try:
                    # refresh=False: the counters and the notifications are
                    # settled once for the lot.
                    if not change(message):
                        continue
                except DatabaseError:
                    raise
                except Exception as error:
                    refused.append(message)
                    logger.warning(
                        "IMAP %s failed for message %s: %s",
                        scrub(what),
                        message.uuid,
                        scrub(error),
                    )
                    continue
                changed.append(message)
                touched.update({source, message.folder_id})
    finally:
        with transaction.atomic():
            settle(changed, touched)
    return Outcome(changed, refused)


def _settle(messages):
    """Count the labels of *messages* again and mark their notifications read,
    once for the lot: what each message's filing left to its caller."""
    refresh_labels_for_messages([message.pk for message in messages])
    pks_by_owner = defaultdict(list)
    for message in messages:
        pks_by_owner[message.account.owner].append(message.pk)
    for owner, pks in pks_by_owner.items():
        settle_message_notifications(owner, pks)


def _retired(messages):
    """Those of *messages* whose filing retired the row rather than
    re-pointing it at the copy."""
    return [message for message in messages if message.deleted_at is not None]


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

    def settle(changed, touched):
        refresh_folders_counts_bulk(touched | {target.pk})
        _settle(_retired(changed))

    return _each(messages, move, "move", settle)


def file_messages(messages, filing):
    """File *messages* the way *filing* says: ``archive``, ``spam`` or
    ``not_spam``."""
    folders = SpecialFolders()

    def settle(changed, touched):
        refresh_folders_counts_bulk(touched)
        _settle(_retired(changed))

    return _each(
        messages,
        lambda message: FILINGS[filing](message, refresh=False, folders=folders),
        filing,
        settle,
    )


def delete_messages(messages, expunge=True):
    """Move *messages* to the Trash, or delete for good those `trash_message`
    does.

    Without *expunge*, a message already in Trash stays there and is answered
    with the changed ones, since it is where it was asked to be. One of an
    account that has no Trash is left out.
    """
    folders = SpecialFolders()

    def settle(changed, touched):
        refresh_folders_counts_bulk(touched)
        # The user is done with a deleted message, wherever it went.
        _settle(changed)

    return _each(
        messages,
        lambda message: trash_message(
            message, refresh=False, expunge=expunge, folders=folders
        ),
        "delete",
        settle,
    )


def label_messages(messages, label, attached):
    """Put *label* on *messages*, or take it off, whatever their account.

    Labels are ours, not the server's: nothing is refused, and the label is
    counted again once for the lot. The caller hands messages and a label of
    one person.
    """
    links = MailMessageLabel.objects.filter(label=label, message__in=messages)
    with transaction.atomic():
        holding = set(links.values_list("message_id", flat=True))
        if attached:
            changed = [message for message in messages if message.pk not in holding]
            MailMessageLabel.objects.bulk_create(
                [MailMessageLabel(message=message, label=label) for message in changed],
                ignore_conflicts=True,
            )
        else:
            changed = [message for message in messages if message.pk in holding]
            links.delete()
        refresh_label_counts(label)
    return Outcome(changed, [])
