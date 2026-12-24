from django.utils.translation import gettext_lazy as _

from workspace.files.queries import FilePermission
from workspace.files.services import tree

from . import ActionRegistry
from .base import UNRESOLVED, ActionCategory, BaseFileAction


@ActionRegistry.register
class LeaveShareAction(BaseFileAction):
    """Give up a share addressed to the user by name.

    Reads ``has_own_share`` (files.services.sharing.with_own_share): a caller
    that did not annotate it is offered nothing. A share with one of the
    user's groups or projects is not theirs to give up, it is every member's,
    and an owner has no share to leave.
    """

    id = "leave_share"
    label = _("Remove from my shares")
    icon = "user-minus"
    category = ActionCategory.DANGER
    node_types = ("file",)
    css_class = "text-error"

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None or permission is None:
            return False
        if file_obj.owner_id == user.id:
            return False
        return getattr(file_obj, "has_own_share", False)


@ActionRegistry.register
class DeleteAction(BaseFileAction):
    id = "delete"
    label = _("Delete")
    icon = "trash-2"
    category = ActionCategory.DANGER
    node_types = ("file", "folder", "shortcut")
    keyboard_shortcut = "Del"
    css_class = "text-error"
    supports_bulk = True

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None:
            return False
        # Cannot delete a root group folder
        if tree.is_group_root(file_obj):
            return False
        return permission is not None and permission >= FilePermission.EDIT
