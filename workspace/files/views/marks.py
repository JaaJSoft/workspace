"""Favorites and pinned folders: what a user marks for themselves.

A mark is a link between the caller and a node, set with `PUT` and removed
with `DELETE`. A selection goes through ``POST /api/v1/files/batch``.
"""

from django.db.models import OuterRef, Subquery
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import ListAPIView

from workspace.common.views import LinkView, ReorderView

from ..models import File, PinnedFolder
from ..queries import annotate_for_serializer
from ..serializers import FileSerializer
from ..services.marks import set_favorite, set_pinned
from ..services.pins import visible_pins
from .context import reachable_node


@extend_schema(tags=["Files"])
@extend_schema_view(
    put=extend_schema(summary="Add a file or a folder to the favorites"),
    delete=extend_schema(summary="Take a file or a folder out of the favorites"),
)
class FavoriteView(LinkView):
    queryset = File.objects.none()
    lookup_field = "uuid"

    def get_object(self):
        node, _permission = reachable_node(self.request.user, self.kwargs["uuid"])
        return node

    def _set(self, node, favorite):
        if not set_favorite(self.request.user, [node.pk], favorite):
            raise PermissionDenied(_("This item cannot be marked."))

    def perform_link(self, node, data):
        self._set(node, True)

    def perform_unlink(self, node):
        self._set(node, False)


@extend_schema(tags=["Files"])
@extend_schema_view(
    put=extend_schema(
        summary="Pin a folder to the sidebar",
        description="After the folders already pinned.",
    ),
    delete=extend_schema(summary="Unpin a folder"),
)
class PinView(LinkView):
    queryset = File.objects.none()
    lookup_field = "uuid"

    def get_object(self):
        node, _permission = reachable_node(self.request.user, self.kwargs["uuid"])
        return node

    def _set(self, node, pinned):
        if node.node_type != File.NodeType.FOLDER:
            raise ValidationError({"detail": _("Only folders can be pinned.")})
        if not set_pinned(self.request.user, [node.pk], pinned):
            raise PermissionDenied(_("This folder cannot be pinned."))

    def perform_link(self, node, data):
        self._set(node, True)

    def perform_unlink(self, node):
        self._set(node, False)


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(
        summary="List the pinned folders",
        description="Those the caller can still open, in the order of their sidebar.",
    )
)
class PinnedListView(ListAPIView):
    queryset = File.objects.none()
    serializer_class = FileSerializer
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        pins = visible_pins(user).order_by()
        position = pins.filter(folder_id=OuterRef("pk")).values("position")[:1]
        folders = File.objects.filter(pk__in=pins.values("folder_id"))
        return (
            annotate_for_serializer(folders, user)
            .annotate(pin_position=Subquery(position))
            .order_by("pin_position", "pk")
        )


@extend_schema(tags=["Files"])
class PinnedReorderView(ReorderView):
    """Put the pinned folders in the order given.

    A pin the list leaves out keeps its place after those it names.
    """

    queryset = File.objects.none()

    def get_queryset(self):
        pins = PinnedFolder.objects.filter(owner=self.request.user)
        return File.objects.filter(pk__in=pins.values("folder_id"))

    @extend_schema(summary="Reorder the pinned folders")
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def perform_reorder(self, folders, data):
        pins = list(
            PinnedFolder.objects.filter(owner=self.request.user).order_by(
                "position", "created_at"
            )
        )
        by_folder = {pin.folder_id: pin for pin in pins}
        named = [by_folder[folder.pk] for folder in folders if folder.pk in by_folder]
        rest = [pin for pin in pins if pin not in named]
        moved = []
        # Numbered from zero again, so two pins never share a position.
        for position, pin in enumerate([*named, *rest]):
            if pin.position != position:
                pin.position = position
                moved.append(pin)
        if moved:
            PinnedFolder.objects.bulk_update(moved, ["position"])
