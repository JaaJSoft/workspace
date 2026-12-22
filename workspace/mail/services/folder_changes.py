"""Creating a folder and changing one, as the API writes it: its name, where
it sits, what it is merged into, and what is only ours (icon, colour, hidden,
left to the assistant or not)."""

import logging

from django.db import DatabaseError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from workspace.common.logging import scrub

from ..models import MailFolder
from .correspondents import queue_count_after_change
from .folder_merge import (
    MergeError,
    check_merge,
    merge_folder,
    promote_alias,
    set_group_hidden,
    unmerge_folder,
)
from .folder_tree import parent_of
from .imap_folders import create_folder, delete_folder, move_folder, rename_folder

logger = logging.getLogger(__name__)

LOCAL_FIELDS = ("icon", "color", "is_hidden", "ai_classify_disabled")

# Keyed by MergeError.code so the answer is built from literals here rather
# than from anything carried on the exception.
MERGE_REFUSALS = {
    "self": gettext_lazy("A folder cannot be merged into itself"),
    "cross_account": gettext_lazy("Only folders of the same account can be merged"),
    "target_is_alias": gettext_lazy(
        "The target folder is already merged into another one"
    ),
    "has_aliases": gettext_lazy("Unmerge this folder's own aliases before merging it"),
}


class FolderRefused(Exception):
    """The change cannot be made: ``field`` is the part of the request at
    fault, ``reason`` what is wrong with it."""

    def __init__(self, field, reason):
        super().__init__(reason)
        self.field = field
        self.reason = reason


class ServerRefused(Exception):
    """The mail server failed or refused; ``reason`` is ours to show."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _on_server(reason, account, call, *args):
    try:
        return call(account, *args)
    # Ours, not the server's: the call writes here once the server answered.
    except DatabaseError:
        raise
    except Exception as error:
        logger.warning("%s for %s: %s", reason, scrub(account.email), scrub(error))
        raise ServerRefused(reason) from None


def _local_values(changes):
    values = {name: changes[name] for name in LOCAL_FIELDS if name in changes}
    if "is_ai_classified" in changes:
        values["ai_classify_disabled"] = not changes["is_ai_classified"]
    return values


def _check_parent(account, parent, folder=None):
    if parent is None:
        return
    if parent.account_id != account.pk:
        raise FolderRefused("parent", _("The parent is a folder of another account."))
    if folder is not None:
        delimiter = account.imap_delimiter or "/"
        if parent.pk == folder.pk or parent.name.startswith(folder.name + delimiter):
            raise FolderRefused("parent", _("A folder cannot be moved into itself."))


def add_folder(account, values):
    """Create a folder on *account*'s server from validated *values*."""
    parent = values.get("parent")
    _check_parent(account, parent)
    folder = _on_server(
        _("Failed to create folder"),
        account,
        create_folder,
        values["display_name"],
        parent.name if parent else "",
    )
    local = _local_values(values)
    if local:
        for field, value in local.items():
            setattr(folder, field, value)
        folder.save(update_fields=[*local, "updated_at"])
    return folder


def _merge_refused(error):
    reason = MERGE_REFUSALS.get(error.code, _("This merge is not allowed"))
    return FolderRefused("alias_of", reason)


def change_folder(folder, changes):
    """Apply validated *changes* to *folder*.

    Everything is checked first, then the server is asked, in one command,
    and only then is anything written here. So a request that is refused,
    by us or by the server, has changed nothing. The one exception is a merge
    another request made impossible while the server renamed or moved the
    folder: that cannot be taken back, so the folder is answered as it now
    stands, renamed or moved but not merged.
    """
    special = folder.folder_type != MailFolder.FolderType.OTHER
    account = folder.account
    moving = "parent" in changes and changes["parent"] != parent_of(folder)
    renaming = (
        "display_name" in changes and changes["display_name"] != folder.display_name
    )
    if changes.get("is_hidden") and special:
        raise FolderRefused("is_hidden", _("Cannot hide a special folder"))
    if moving:
        if special:
            raise FolderRefused("parent", _("Cannot move a special folder"))
        _check_parent(account, changes["parent"], folder)
    target = changes.get("alias_of")
    if target is not None:
        try:
            check_merge(folder, target)
        except MergeError as error:
            raise _merge_refused(error) from None

    if moving:
        parent = changes["parent"]
        _on_server(
            _("Failed to move folder"),
            account,
            move_folder,
            folder,
            parent.name if parent else "",
            changes["display_name"] if renaming else None,
        )
    elif renaming:
        _on_server(
            _("Failed to rename folder"),
            account,
            rename_folder,
            folder,
            changes["display_name"],
        )

    if "alias_of" in changes:
        if target is None:
            unmerge_folder(folder)
        else:
            try:
                merge_folder(folder, target)
            # Only a merge that landed on the pair since the check above.
            except MergeError as error:
                if not (moving or renaming):
                    raise _merge_refused(error) from None
                logger.info(
                    "Merge of folder %s refused after its rename: %s",
                    folder.uuid,
                    error.code,
                )
        folder.refresh_from_db()

    local = _local_values(changes)
    # Hiding the folder others are merged into hides the whole group.
    if "is_hidden" in local and folder.aliases.exists():
        set_group_hidden(folder, local.pop("is_hidden"))
    if local:
        for field, value in local.items():
            setattr(folder, field, value)
        folder.save(update_fields=[*local, "updated_at"])
    return folder


def remove_folder(folder):
    """Delete *folder* on its server, with the messages it holds here."""
    if folder.folder_type != MailFolder.FolderType.OTHER:
        raise FolderRefused(None, _("Cannot delete a special folder"))
    # Before, not after: delete_folder ends with folder.delete(), and the
    # FK's SET_NULL would scatter the group into standalone folders with no
    # heir to hold it together. If the server then refuses, the group has
    # re-formed under the heir and this folder is standalone - every folder
    # still visible, no mail lost, and the retry succeeds.
    promote_alias(folder)
    _on_server(_("Failed to delete folder"), folder.account, delete_folder, folder)
    queue_count_after_change(folder.account, folder)
