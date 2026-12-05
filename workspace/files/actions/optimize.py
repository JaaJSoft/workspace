from django.utils.translation import gettext_lazy as _

from workspace.files.queries import FilePermission
from workspace.files.services.conversions import conversion_for
from workspace.files.services.scanning.policy import is_blocked

from . import ActionRegistry
from .base import UNRESOLVED, ActionCategory, BaseFileAction


@ActionRegistry.register
class OptimizeAction(BaseFileAction):
    """Convert a file to a smaller format (services/optimization.py)."""

    id = "optimize"
    label = _("Optimize")
    icon = "shrink"
    category = ActionCategory.EDIT
    node_types = ("file",)
    supports_bulk = True

    def is_available(self, user, file_obj, *, permission, journal_folder=UNRESOLVED):
        if file_obj.deleted_at is not None or not file_obj.content:
            return False
        if conversion_for(file_obj) is None or is_blocked(file_obj):
            return False
        # The file changes name as well as content.
        if permission is None or permission < FilePermission.EDIT:
            return False
        return not (file_obj.is_locked() and file_obj.locked_by_id != user.pk)
