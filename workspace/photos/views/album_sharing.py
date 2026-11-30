"""Sharing an album: its members, leaving it, its public links.

Every member may read who else is in the album. Changing the members or the
links answers to the album's ``share`` action, the same gate its menu reads.
An album the caller cannot open is a 404, never a 403.
"""

from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import (
    DestroyAPIView,
    GenericAPIView,
    ListCreateAPIView,
    UpdateAPIView,
)
from rest_framework.response import Response

from workspace.common.mixins import CacheControlMixin

from ..models import AlbumLink, AlbumShare
from ..queries import reachable_album
from ..serializers import (
    AlbumLeaveSerializer,
    AlbumLinkSerializer,
    AlbumShareSerializer,
)
from ..services.album_sharing import (
    change_share_role,
    create_link,
    leave_album,
    remove_share,
    share_album,
)
from .context import AlbumContextMixin

_TARGETS = {
    "shared_with": "user",
    "shared_with_group": "group",
    "shared_with_project": "project",
}


def _shares(album):
    return (
        AlbumShare.objects.filter(album=album)
        .select_related("shared_with", "shared_with_group", "shared_with_project")
        .order_by("created_at", "uuid")
    )


@extend_schema(tags=["Photos - Album sharing"])
@extend_schema_view(
    get=extend_schema(
        summary="List who an album is shared with",
        description=(
            "Each share names a user, a group or a project, with its role. "
            "Who holds the album is read on the album itself."
        ),
    ),
    post=extend_schema(
        summary="Share an album",
        description=(
            "With a `user`, a `group` or a `project`, and a `role` (viewer, "
            "contributor or manager). The people it reaches are notified."
        ),
    ),
)
class AlbumShareListView(AlbumContextMixin, CacheControlMixin, ListCreateAPIView):
    queryset = AlbumShare.objects.none()
    serializer_class = AlbumShareSerializer
    pagination_class = None
    album_action = {"POST": "share"}
    cache_no_store = True

    def get_queryset(self):
        return _shares(self.album)

    def perform_create(self, serializer):
        values = serializer.validated_data
        target = {
            name: values[column]
            for column, name in _TARGETS.items()
            if values.get(column) is not None
        }
        share, _created = share_album(
            self.album, role=values["role"], acting_user=self.request.user, **target
        )
        serializer.instance = share


class _ShareOfAlbumMixin(AlbumContextMixin):
    """A share addressed by its own uuid: its album is found from the row,
    and a share of an album out of reach answers like one that is not there."""

    queryset = AlbumShare.objects.none()
    serializer_class = AlbumShareSerializer
    lookup_field = "uuid"
    album_action = "share"

    def resolve_album(self, uuid, **kwargs):
        share = AlbumShare.objects.filter(pk=uuid).values("album_id").first()
        if share is None:
            return None
        return reachable_album(self.request.user, share["album_id"])

    def get_queryset(self):
        return _shares(self.album)


@extend_schema(tags=["Photos - Album sharing"])
@extend_schema_view(
    patch=extend_schema(
        summary="Change the role of a share",
        description="The people it reaches are notified.",
    ),
    delete=extend_schema(
        summary="Stop sharing an album with someone",
        description="The photos they added stay in the album.",
    ),
)
class AlbumShareDetailView(_ShareOfAlbumMixin, UpdateAPIView, DestroyAPIView):
    http_method_names = ["patch", "delete", "options"]

    def perform_update(self, serializer):
        role = serializer.validated_data.get("role")
        if role is not None:
            change_share_role(serializer.instance, role, acting_user=self.request.user)

    def perform_destroy(self, share):
        remove_share(share, acting_user=self.request.user)


@extend_schema(tags=["Photos - Album sharing"])
class AlbumLeaveView(AlbumContextMixin, GenericAPIView):
    serializer_class = AlbumLeaveSerializer
    album_kwarg = "uuid"
    album_action = "leave"

    @extend_schema(
        summary="Leave an album",
        description=(
            "Give up the caller's own share of the album. With "
            "`remove_items`, the photos they added leave with them; "
            "otherwise they stay in it."
        ),
        responses={204: None},
    )
    def post(self, request, *args, **kwargs):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        leave_album(
            self.album, request.user, remove_items=body.validated_data["remove_items"]
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


def _links(album):
    return AlbumLink.objects.filter(album=album).order_by("-created_at", "-uuid")


@extend_schema(tags=["Photos - Album sharing"])
@extend_schema_view(
    get=extend_schema(summary="List the public links of an album"),
    post=extend_schema(
        summary="Create a public link to an album",
        description=(
            "Anyone with the link sees the album without an account. "
            "`password` and `expires_at` are optional."
        ),
    ),
)
class AlbumLinkListView(AlbumContextMixin, CacheControlMixin, ListCreateAPIView):
    queryset = AlbumLink.objects.none()
    serializer_class = AlbumLinkSerializer
    pagination_class = None
    album_action = "share"
    cache_no_store = True

    def get_queryset(self):
        return _links(self.album)

    def perform_create(self, serializer):
        serializer.instance = create_link(
            self.album, acting_user=self.request.user, **serializer.validated_data
        )


@extend_schema(tags=["Photos - Album sharing"])
@extend_schema_view(delete=extend_schema(summary="Revoke a public link"))
class AlbumLinkDetailView(AlbumContextMixin, DestroyAPIView):
    queryset = AlbumLink.objects.none()
    serializer_class = AlbumLinkSerializer
    lookup_field = "uuid"
    album_action = "share"

    def resolve_album(self, uuid, **kwargs):
        link = AlbumLink.objects.filter(pk=uuid).values("album_id").first()
        if link is None:
            return None
        return reachable_album(self.request.user, link["album_id"])

    def get_queryset(self):
        return _links(self.album)
