"""The folder photos imported from the Photos page land in.

Stored as a folder uuid in the `photos` / `import_folder` user setting. Until
the user picks one, imports go to a root folder named "Pictures" in their
language, created on the first import (never on a page view: a user who never
imports should not find a folder they did not ask for).
"""

from django.db import transaction
from django.utils import translation
from django.utils.translation import gettext, gettext_noop

from workspace.common.uuids import parse_uuid_or_none
from workspace.files.models import File
from workspace.files.queries import user_files_qs, user_group_files_qs
from workspace.files.services import tree
from workspace.files.webdav.namespace import dav_path, personal_dav_path
from workspace.users.services.settings import (
    get_setting,
    get_user_language,
    set_setting,
)

MODULE = "photos"
IMPORT_FOLDER = "import_folder"
DEFAULT_NAME = gettext_noop("Pictures")


def default_name(user):
    """The default folder's name, in *user*'s language."""
    with translation.override(get_user_language(user)):
        return gettext(DEFAULT_NAME)


def _writable_folders(user):
    """The folders *user* can add files to: their own and their groups'."""
    return (user_files_qs(user) | user_group_files_qs(user)).filter(
        node_type=File.NodeType.FOLDER
    )


def writable_folder(user, folder_uuid):
    """The folder *folder_uuid* names if *user* may import into it, else None."""
    folder_uuid = parse_uuid_or_none(folder_uuid)
    if folder_uuid is None:
        return None
    return _writable_folders(user).filter(uuid=folder_uuid).first()


def _default_folder(user):
    return (
        user_files_qs(user)
        .filter(
            node_type=File.NodeType.FOLDER,
            parent__isnull=True,
            name=default_name(user),
        )
        .first()
    )


def import_folder(user):
    """The folder imports go to, or None while the default one does not exist.

    Side-effect free: a chosen folder that was trashed or left behind falls
    back to the default one.
    """
    chosen = writable_folder(user, get_setting(user, MODULE, IMPORT_FOLDER))
    return chosen or _default_folder(user)


def ensure_import_folder(user):
    """The folder imports go to, creating the default one when missing.

    Once it exists it only reads: a transaction would hold SQLite's write lock
    while the settings are read from the cache.
    """
    folder = import_folder(user)
    if folder is None:
        with transaction.atomic():
            # Looked up again in the transaction: on SQLite it only begins
            # once any other writer has committed, so an import started
            # alongside this one has created it by then.
            folder = _default_folder(user) or tree.create_folder(
                user,
                default_name(user),
                icon="image",
                color="primary",
                acting_user=user,
            )
    if get_setting(user, MODULE, IMPORT_FOLDER) != str(folder.uuid):
        set_setting(user, MODULE, IMPORT_FOLDER, str(folder.uuid))
    return folder


def import_folder_data(user, folder):
    """What the API answers about *user*'s import folder, for
    ``ImportFolderSerializer``; None is the default one, not created yet.

    ``dav_path`` is where a phone backup app writes into it, under the WebDAV
    mount: offered for a personal folder only.
    """
    if folder is None:
        name = default_name(user)
        return {
            "folder": None,
            "name": name,
            "path": name,
            "group": None,
            "dav_path": personal_dav_path(name),
        }
    return {
        "folder": folder,
        "name": folder.name,
        "path": folder.path or folder.name,
        "group": folder.group if folder.group_id else None,
        "dav_path": None if folder.group_id else dav_path(folder),
    }


def choose_import_folder(user, folder):
    set_setting(user, MODULE, IMPORT_FOLDER, str(folder.uuid))
