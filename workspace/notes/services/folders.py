"""The folders My Notes and the journal can be kept in."""

from workspace.common.uuids import parse_uuid_or_none
from workspace.files.models import File
from workspace.files.queries import user_files_qs


def own_folder(user, folder_uuid):
    """The personal folder *folder_uuid* names, or None.

    A group's folder is not one: My Notes and the journal are the user's own.
    """
    folder_uuid = parse_uuid_or_none(folder_uuid)
    if folder_uuid is None:
        return None
    return (
        user_files_qs(user)
        .filter(uuid=folder_uuid, node_type=File.NodeType.FOLDER)
        .first()
    )
