"""Where a folder sits among the others of its account.

A mailbox has no parent column: its name is its whole path on the server
(``Projects/Launch``), cut by the account's delimiter. The parent is the
folder whose name is the path above.
"""

from ..models import MailFolder


def _parent_path(folder):
    delimiter = folder.account.imap_delimiter or "/"
    path, _separator, _leaf = folder.name.rpartition(delimiter)
    return path


def folder_parents(folders):
    """``{folder.pk: parent or None}`` for *folders*, their accounts loaded.

    A parent that is among *folders* is taken from there; the others are
    read in one query.
    """
    known = {(folder.account_id, folder.name): folder for folder in folders}
    wanted = {
        folder.pk: (folder.account_id, path)
        for folder in folders
        if (path := _parent_path(folder))
    }
    missing = {key for key in wanted.values() if key not in known}
    if missing:
        found = MailFolder.objects.filter(
            account_id__in={account_id for account_id, _path in missing},
            name__in={path for _account_id, path in missing},
        )
        known.update({(row.account_id, row.name): row for row in found})
    return {folder.pk: known.get(wanted.get(folder.pk)) for folder in folders}


def parent_of(folder):
    """The folder *folder* sits in, or None at the root of its account."""
    return folder_parents([folder])[folder.pk]
