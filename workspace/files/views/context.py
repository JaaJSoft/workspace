"""The node a request is about, and what its caller may do to it."""

from django.utils.translation import gettext as _
from rest_framework.exceptions import NotFound, PermissionDenied

from workspace.common.views import named_rows

from ..models import File
from ..queries import (
    annotate_for_serializer,
    get_permission,
    get_permissions_bulk,
    reachable_among,
    trash_permission,
)
from ..services.listing import queried_nodes
from ..services.scanning.policy import blocked_reason


def answered_nodes(user, pks):
    """The nodes *pks* ready for ``FileSerializer``, for a caller that has
    checked *user* can open each of them."""
    return annotate_for_serializer(File.objects.filter(pk__in=pks), user)


def answered_node(user, pk):
    return answered_nodes(user, [pk]).get()


def named_nodes(user, uuids):
    """The live nodes *uuids* name, in the order asked.

    One *user* cannot open refuses the request and is named in the refusal,
    exactly like one that does not exist.
    """
    return named_rows(reachable_among(user, uuids), uuids)


def queried_live_nodes(request, query):
    """The live nodes the listing *query* names, in listing order: what
    ``named_nodes`` answers for a selection named by its listing. Each is
    asked again whether the caller can open it, as a node named by its uuid is.
    """
    listed = queried_nodes(request, query, ordered=True)
    live = [node for node in listed if node.deleted_at is None]
    permissions = get_permissions_bulk(request.user, live)
    return [node for node in live if permissions[node.pk] is not None]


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
