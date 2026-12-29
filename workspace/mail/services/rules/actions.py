"""Action runner for the rules engine.

Each handler returns a dict ``{type, ok, ...details}`` that the engine
includes in the ``MailRuleLog.actions_applied`` audit field. Errors are
caught and turned into ``{ok: False, error: '<kind>'}`` so a single
failure doesn't abort the rest of the rule.
"""

import logging
from collections import defaultdict
from typing import Any

from django.db import transaction

from workspace.common.logging import scrub

from ...models import MailFolder, MailLabel, MailMessage
from ...queries import canonical_folder, canonical_folder_id
from ..counts import (
    refresh_folders_counts_bulk,
    refresh_label_counts,
    refresh_labels_for_messages,
)
from ..notifications import settle_message_notifications
from ..triage import (
    KEPT_IN_TRASH,
    SpecialFolders,
    flag_operations,
    move_to_folder,
    set_flag,
    set_label,
    trash_message,
)
from .schema import (
    AddLabelAction,
    DeleteAction,
    MarkReadAction,
    MarkUnreadAction,
    MoveToFolderAction,
    RemoveLabelAction,
    StarAction,
    UnstarAction,
)

logger = logging.getLogger(__name__)


class ActionBatch:
    """What actions running on many messages share.

    The labels and folders they name are looked up once, and the counters
    and notifications their writes leave behind are settled once, by
    `finish`.
    """

    def __init__(self):
        self.special_folders = SpecialFolders()
        self._labels = {}
        self._targets = {}
        self._folders_to_count = set()
        self._labels_to_count = {}
        self._messages_to_count = []
        self._messages_to_settle = []

    def label(self, label_id, owner_id):
        """The owner's label `label_id`, or None."""
        key = (label_id, owner_id)
        if key not in self._labels:
            self._labels[key] = MailLabel.objects.filter(
                uuid=label_id, owner_id=owner_id
            ).first()
        return self._labels[key]

    def target(self, folder_id, account_id):
        """The canonical folder of the account's folder `folder_id`, or None."""
        key = (folder_id, account_id)
        if key not in self._targets:
            folder = MailFolder.objects.filter(
                uuid=folder_id, account_id=account_id
            ).first()
            self._targets[key] = canonical_folder(folder) if folder else None
        return self._targets[key]

    def labelled(self, label):
        self._labels_to_count[label.pk] = label

    def flagged(self, message, field):
        self._folders_to_count.add(message.folder_id)
        if field == "is_read":
            self._messages_to_count.append(message.pk)

    def moved(self, message, source_id, target_id):
        self._folders_to_count.update({source_id, target_id})
        # Retired rather than re-pointed at the copy.
        if message.deleted_at is not None:
            self._messages_to_count.append(message.pk)
            self.settle(message)

    def settle(self, message):
        self._messages_to_settle.append(message)

    def finish(self):
        """Count again what the actions changed, and mark read the
        notifications of the messages they were done with."""
        if not (
            self._folders_to_count
            or self._labels_to_count
            or self._messages_to_count
            or self._messages_to_settle
        ):
            return
        pks_by_owner = defaultdict(dict)
        for message in self._messages_to_settle:
            pks_by_owner[message.account.owner][message.pk] = None
        with transaction.atomic():
            refresh_folders_counts_bulk(self._folders_to_count)
            refresh_label_counts(self._labels_to_count.values())
            refresh_labels_for_messages(list(dict.fromkeys(self._messages_to_count)))
            for owner, pks in pks_by_owner.items():
                settle_message_notifications(owner, pks)


def _ok(type_: str, **details) -> dict:
    return {"type": type_, "ok": True, **details}


def _err(type_: str, error: str) -> dict:
    return {"type": type_, "ok": False, "error": error}


def _add_label(action: AddLabelAction, message: MailMessage, batch) -> dict:
    label = batch.label(action.label_id, message.account.owner_id)
    if label is None:
        return _err("add_label", "label_not_found")
    set_label(message, label, attached=True, refresh=False)
    batch.labelled(label)
    return _ok("add_label", label_id=str(label.uuid))


def _remove_label(action: RemoveLabelAction, message: MailMessage, batch) -> dict:
    label = batch.label(action.label_id, message.account.owner_id)
    removed = False
    if label is not None:
        removed = set_label(message, label, attached=False, refresh=False)
        batch.labelled(label)
    return _ok("remove_label", label_id=str(action.label_id), removed=int(removed))


def _flag(message: MailMessage, flag: str, type_: str, batch) -> dict:
    result = _ok(type_)
    if not set_flag(message, flag, refresh=False):
        logger.warning("IMAP %s failed for message %s", type_, message.uuid)
        result["imap_warning"] = "imap_failed"
    _remote, _imap_flag, field, _value = flag_operations()[flag]
    batch.flagged(message, field)
    return result


def _mark_read(action: MarkReadAction, message: MailMessage, batch) -> dict:
    return _flag(message, "read", "mark_read", batch)


def _mark_unread(action: MarkUnreadAction, message: MailMessage, batch) -> dict:
    return _flag(message, "unread", "mark_unread", batch)


def _star(action: StarAction, message: MailMessage, batch) -> dict:
    return _flag(message, "starred", "star", batch)


def _unstar(action: UnstarAction, message: MailMessage, batch) -> dict:
    return _flag(message, "unstarred", "unstar", batch)


def _move_to_folder(action: MoveToFolderAction, message: MailMessage, batch) -> dict:
    target = batch.target(action.folder_id, message.account_id)
    if target is None:
        return _err("move_to_folder", "folder_not_in_account")
    if canonical_folder_id(message.folder) == target.pk:
        return _ok("move_to_folder", folder_id=str(target.uuid), noop=True)
    source = message.folder_id
    try:
        move_to_folder(message, target, refresh=False)
    except Exception as e:
        logger.warning("IMAP move failed for message %s: %s", message.uuid, scrub(e))
        return _err("move_to_folder", "imap_failed")
    batch.moved(message, source, target.pk)
    return _ok("move_to_folder", folder_id=str(target.uuid))


def _delete(action: DeleteAction, message: MailMessage, batch) -> dict:
    """Move the message to Trash. A rule never deletes anything for good.

    It runs unattended, on every incoming message, from conditions that can
    match more than their author meant: a message already in Trash stays
    there, and an account without one keeps the message where it is.
    """
    source = message.folder_id
    try:
        outcome = trash_message(
            message, refresh=False, expunge=False, folders=batch.special_folders
        )
    except Exception as e:
        logger.warning("IMAP move failed for message %s: %s", message.uuid, scrub(e))
        return _err("delete", "imap_failed")
    if outcome is None:
        return _err("delete", "no_trash_folder")
    if outcome == KEPT_IN_TRASH:
        # Not redundant: apply_rule_to_folder runs this handler against
        # existing messages, which can carry an unread notification.
        batch.settle(message)
        return _ok("delete", noop=True)
    trash = batch.special_folders.get(message.account, MailFolder.FolderType.TRASH)
    batch.moved(message, source, trash.pk)
    batch.settle(message)
    return _ok("delete")


HANDLERS: dict[type, Any] = {
    AddLabelAction: _add_label,
    RemoveLabelAction: _remove_label,
    MarkReadAction: _mark_read,
    MarkUnreadAction: _mark_unread,
    StarAction: _star,
    UnstarAction: _unstar,
    MoveToFolderAction: _move_to_folder,
    DeleteAction: _delete,
}


def apply_action(action, message: MailMessage, batch=None) -> dict:
    """Dispatch ``action`` against ``message`` and return an audit dict.

    Wraps the handler in a try/except so a failing action records the error
    rather than aborting the rule. Callers (the engine) decide whether to
    short-circuit based on the action type, not on success.

    A caller running actions on many messages passes its `ActionBatch` and
    finishes it once; without one, the counters follow each action.
    """
    handler = HANDLERS.get(type(action))
    if handler is None:
        return _err(getattr(action, "type", "unknown"), "no_handler")
    alone = batch is None
    if alone:
        batch = ActionBatch()
    try:
        # No outer transaction.atomic here: IMAP calls would otherwise
        # extend row locks across a network round-trip. Multi-statement DB
        # work has its own tight atomic block, in the triage service the
        # handler calls or in `ActionBatch.finish`.
        result = handler(action, message, batch)
        if alone:
            batch.finish()
        return result
    except Exception as e:
        logger.exception("action %s failed on message %s", action.type, message.uuid)
        return _err(action.type, scrub(str(e))[:200])
