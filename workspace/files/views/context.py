"""The node a request is about, and what its caller may do to it."""

from django.db.models.functions import Lower
from django.utils.translation import gettext as _
from rest_framework.exceptions import NotFound, PermissionDenied

from ..models import File
from ..queries import (
    annotate_for_serializer,
    get_permission,
    reachable_files,
    trash_permission,
)
from ..services.scanning.policy import blocked_reason


def listed_files(user):
    """The live nodes *user* can open, ready for ``FileSerializer``: folders
    and files apart, by name."""
    return annotate_for_serializer(reachable_files(user), user).order_by(
        "node_type", Lower("name"), "pk"
    )


def reachable_node(user, uuid, *, include_trashed=False):
    """The node behind *uuid* and *user*'s permission on it.

    One out of reach is a 404, exactly like one that does not exist.
    *include_trashed* also finds a trashed node, for the reads the trash
    previews through, under the permission the trash gives on it.
    """
    nodes = File.objects.filter(pk=uuid).select_related("locked_by")
    if not include_trashed:
        nodes = nodes.filter(deleted_at__isnull=True)
    node = nodes.first()
    if node is None:
        raise NotFound()
    if node.deleted_at is not None:
        permission = trash_permission(user, node)
    else:
        permission = get_permission(user, node)
    if permission is None:
        raise NotFound()
    return node, permission


def refuse_quarantined(node):
    """403 naming the verdict when the malware policy denies *node*."""
    reason = blocked_reason(node)
    if reason is not None:
        raise PermissionDenied({"detail": _("File is quarantined."), "reason": reason})


class NodeMixin:
    """Resolves ``self.node`` and ``self.permission`` before the handler runs.

    ``needs`` names the least permission a method takes: below it the node
    is visible and the request refused, a 403.
    """

    node_kwarg = "uuid"
    include_trashed = False
    needs = {}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.node, self.permission = reachable_node(
            request.user, kwargs[self.node_kwarg], include_trashed=self.include_trashed
        )
        needed = self.needs.get(request.method)
        if needed is not None and self.permission < needed:
            raise PermissionDenied()
