from django.utils.translation import gettext_lazy as _

from workspace.files.queries import FilePermission
from workspace.files.services import tree
from workspace.files.services.ai_edits import can_ai_edit_type
from workspace.files.services.image_edits import can_edit_type
from workspace.files.services.scanning.policy import is_blocked

from . import ActionRegistry
from .base import UNRESOLVED, ActionCategory, BaseFileAction


@ActionRegistry.register
class RenameAction(BaseFileAction):
    id = "rename"
    label = _("Rename")
    icon = "pencil"
    category = ActionCategory.EDIT
    node_types = ("file", "folder", "shortcut")
    keyboard_shortcut = "F2"

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None:
            return False
        # Cannot rename a root group folder
        if tree.is_group_root(file_obj):
            return False
        # Journal notes are auto-named by date; renaming would break the
        # "today's note" auto-selection logic in the notes UI.
        from workspace.notes.services.journal import is_journal_note, journal_folder_id

        if journal_folder is UNRESOLVED:
            journal_folder = journal_folder_id(user)
        if is_journal_note(user, file_obj, journal_folder):
            return False
        return permission is not None and permission >= FilePermission.EDIT


@ActionRegistry.register
class CutAction(BaseFileAction):
    id = "cut"
    label = _("Cut")
    icon = "scissors"
    category = ActionCategory.EDIT
    node_types = ("file", "folder", "shortcut")
    keyboard_shortcut = "Ctrl+X"
    supports_bulk = True

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None:
            return False
        # Cannot cut a root group folder (structural, one per group)
        if tree.is_group_root(file_obj):
            return False
        return permission is not None and permission >= FilePermission.EDIT


@ActionRegistry.register
class CopyAction(BaseFileAction):
    id = "copy"
    label = _("Copy")
    icon = "copy"
    category = ActionCategory.EDIT
    node_types = ("file", "folder", "shortcut")
    keyboard_shortcut = "Ctrl+C"
    supports_bulk = True

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None:
            return False
        # Cannot copy a root group folder (structural, one per group)
        if tree.is_group_root(file_obj):
            return False
        # A copy would carry the bytes out of quarantine.
        if is_blocked(file_obj):
            return False
        return permission is not None and permission >= FilePermission.EDIT


@ActionRegistry.register
class PasteIntoAction(BaseFileAction):
    id = "paste_into"
    label = _("Paste into folder")
    icon = "clipboard-paste"
    category = ActionCategory.EDIT
    node_types = ("folder",)

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None:
            return False
        return permission is not None and permission >= FilePermission.EDIT


@ActionRegistry.register
class EditImageAction(BaseFileAction):
    """Rotate and crop an image, its bytes untouched (services/image_edits.py)."""

    id = "edit_image"
    label = _("Crop & rotate")
    icon = "crop"
    category = ActionCategory.EDIT
    node_types = ("file",)

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None or not file_obj.content:
            return False
        if not can_edit_type(file_obj.type) or is_blocked(file_obj):
            return False
        # Everyone who opens the file sees the edit: it is a write.
        if permission is None or permission < FilePermission.WRITE:
            return False
        return not (file_obj.is_locked() and file_obj.locked_by_id != user.pk)

    def serialize(self, file_obj):
        data = super().serialize(file_obj)
        data["state"] = {"is_edited": bool(file_obj.image_edit)}
        return data


@ActionRegistry.register
class AIEditImageAction(BaseFileAction):
    """Draw a new picture out of an image and a prompt (services/ai_edits.py).

    The file itself is left alone. What it takes is the instance's AI budget,
    so it is not offered on what somebody else shared.
    """

    id = "ai_edit_image"
    label = _("AI Edit")
    icon = "wand-2"
    category = ActionCategory.EDIT
    node_types = ("file",)

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        from django.conf import settings

        from workspace.ai.client import is_ai_enabled

        if not (settings.AI_IMAGE_MODEL and is_ai_enabled()):
            return False
        if file_obj.deleted_at is not None or not file_obj.content:
            return False
        if not can_ai_edit_type(file_obj.type) or is_blocked(file_obj):
            return False
        return permission is not None and permission >= FilePermission.EDIT
