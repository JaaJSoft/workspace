"""Albums, their items and their order.

Every write is gated by the album action registry, the same answer
``POST /api/v1/photos/albums/available-actions`` gives the client, so a menu
never offers what the endpoint refuses. An album the caller cannot open is a
404, never a 403: the two cases must read the same. So does an item: a photo
the caller does not see in the album answers like one it does not hold.
"""

from django.db.models import F
from django.db.models.functions import Lower
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.response import Response

from workspace.common.views import (
    AvailableActionsView,
    BatchView,
    LinkView,
    rows_in_order,
)
from workspace.files.models import File

from ..actions import AlbumActionRegistry
from ..models import Album, AlbumItem
from ..queries import (
    OWNER,
    album_roles,
    contributable_among,
    direct_share_album_ids,
    library_among,
    user_albums,
    visible_album_items,
    visible_item_ids,
)
from ..serializers import (
    AlbumItemMoveSerializer,
    AlbumItemSerializer,
    AlbumSerializer,
)
from ..services.albums import (
    add_items,
    create_album,
    move_items,
    removable,
    remove_items,
)
from .context import AlbumContextMixin

# The action each writable field of an album answers to.
FIELD_ACTIONS = {
    "title": "rename",
    "description": "edit_description",
    "sort_mode": "change_sort",
    "cover": "set_cover",
    "allow_download": "share",
}


def _albums(user):
    return (
        user_albums(user)
        .select_related("owner", "group")
        .order_by(Lower("title"), "uuid")
    )


@extend_schema(tags=["Photos - Albums"])
@extend_schema_view(
    get=extend_schema(
        summary="List albums",
        description="The albums the caller can open, by title.",
    ),
    post=extend_schema(
        summary="Create an album",
        description="A personal album of the caller, empty.",
    ),
)
class AlbumListView(ListCreateAPIView):
    queryset = Album.objects.none()
    serializer_class = AlbumSerializer
    pagination_class = None

    def get_queryset(self):
        return _albums(self.request.user)

    def perform_create(self, serializer):
        # A cover is one of the album's photos: a new album has none to name.
        values = {k: v for k, v in serializer.validated_data.items() if k != "cover"}
        serializer.instance = create_album(self.request.user, **values)


@extend_schema(tags=["Photos - Albums"])
@extend_schema_view(
    get=extend_schema(summary="Get an album"),
    patch=extend_schema(
        summary="Update an album",
        description=(
            "Rename it, change its description or its sort mode, pick its "
            "cover, or say whether viewers may download (`allow_download`). "
            "Each field answers to its own action of the album."
        ),
    ),
    delete=extend_schema(
        summary="Delete an album",
        description="The photos stay where they are in Files.",
    ),
)
class AlbumDetailView(AlbumContextMixin, RetrieveUpdateDestroyAPIView):
    queryset = Album.objects.none()
    serializer_class = AlbumSerializer
    album_kwarg = "uuid"
    album_action = {"DELETE": "delete"}
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_object(self):
        return self.album

    def perform_update(self, serializer):
        changes = serializer.validated_data
        for field, action in FIELD_ACTIONS.items():
            if field in changes:
                self.require_action(action)
        if changes:
            for field, value in changes.items():
                setattr(self.album, field, value)
            self.album.save(update_fields=[*changes, "updated_at"])
        serializer.instance = _albums(self.request.user).get(pk=self.album.pk)


@extend_schema(tags=["Photos - Albums"], summary="Get the actions available on albums")
class AlbumAvailableActionsView(AvailableActionsView):
    def get_available_actions(self, uuids):
        user = self.request.user
        albums = list(user_albums(user).filter(pk__in=uuids))
        roles = album_roles(user, albums)
        direct = direct_share_album_ids(user, albums)
        return {
            album.pk: AlbumActionRegistry.get_available_actions(
                user, album, role=roles.get(album.pk), direct=album.pk in direct
            )
            for album in albums
        }


# --- items -------------------------------------------------------------------------


def _items(user, album):
    items = visible_album_items(user, [album]).select_related(
        "file__media_item", "added_by"
    )
    if album.sort_mode == Album.SortMode.MANUAL:
        return items.order_by("position", "file_id")
    return items.order_by(
        F("file__media_item__taken_at").desc(nulls_last=True), "-added_at", "-uuid"
    )


def _answered_items(user, album, file_ids):
    """The items of *album* among *file_ids* that *user* sees, ready for
    ``AlbumItemSerializer``."""
    seen = visible_item_ids(user, album, file_ids)
    return AlbumItem.objects.filter(album=album, file_id__in=seen).select_related(
        "file__media_item", "added_by"
    )


def _addable(user, role, uuids):
    """The photos and videos among *uuids* the caller may put in an album.

    An owner may add anything they can open: what others may not open stays
    theirs alone (see ``queries.visible_album_items``). An invited member
    adds their own photos and their groups', the ones they can share.
    """
    if role == OWNER:
        return library_among(user, uuids)
    return contributable_among(user, uuids)


@extend_schema(tags=["Photos - Albums"])
@extend_schema_view(
    get=extend_schema(
        summary="List the photos and videos of an album",
        description=(
            "Those the caller sees in it, in the album's order: the most "
            "recently taken first, or its own order when sorted by hand."
        ),
    )
)
class AlbumItemListView(AlbumContextMixin, ListAPIView):
    queryset = AlbumItem.objects.none()
    serializer_class = AlbumItemSerializer

    def get_queryset(self):
        return _items(self.request.user, self.album)


@extend_schema(tags=["Photos - Albums"])
@extend_schema_view(
    put=extend_schema(
        summary="Put a photo in an album",
        description="A photo or a video of the caller's library, at the end.",
    ),
    delete=extend_schema(
        summary="Take a photo out of an album",
        description=(
            "The file stays where it is in Files. A contributor may only take "
            "out the photos they added."
        ),
    ),
)
class AlbumItemView(AlbumContextMixin, LinkView):
    queryset = File.objects.none()
    lookup_field = "uuid"
    album_action = {"PUT": "add_items", "DELETE": "remove_items"}

    def get_queryset(self):
        # DELETE answers on its own: only PUT reads the photo named.
        return _addable(self.request.user, self.role, [self.kwargs["uuid"]])

    def perform_link(self, file_obj, data):
        add_items(self.album, [file_obj], added_by=self.request.user)

    def delete(self, request, *args, **kwargs):
        # Not there, or not for the caller to see: nothing left to take out.
        present = visible_item_ids(request.user, self.album, [kwargs["uuid"]])
        if present:
            _require_removable(self, present)
            remove_items(self.album, present)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _require_removable(view, file_ids):
    allowed = removable(view.album, file_ids, user=view.request.user, role=view.role)
    if not set(file_ids) <= allowed:
        raise PermissionDenied(
            _("A contributor may only take out the photos they added.")
        )


@extend_schema(tags=["Photos - Albums"])
class AlbumItemBatchView(AlbumContextMixin, BatchView):
    """Put a selection of photos in an album, or take one out of it.

    `add` answers the items added: a photo already in the album is skipped.
    `remove` takes them out; the files stay where they are in Files.
    """

    queryset = File.objects.none()
    serializer_class = AlbumItemSerializer
    batch_name = "AlbumItem"
    batch_actions = {"add": None, "remove": None}
    album_action = None

    def get_rows(self, uuids):
        user = self.request.user
        if self.request.data.get("action") == "add":
            return rows_in_order(_addable(user, self.role, uuids), uuids)
        seen = visible_item_ids(user, self.album, uuids)
        return rows_in_order(File.objects.filter(pk__in=seen), uuids)

    def perform_add(self, files, data):
        self.require_action("add_items")
        already = set(
            AlbumItem.objects.filter(album=self.album, file__in=files).values_list(
                "file_id", flat=True
            )
        )
        add_items(self.album, files, added_by=self.request.user)
        added = [f.pk for f in files if f.pk not in already]
        found = {
            item.file_id: item
            for item in _answered_items(self.request.user, self.album, added)
        }
        return [found[pk] for pk in added if pk in found]

    def perform_remove(self, files, data):
        self.require_action("remove_items")
        file_ids = [f.pk for f in files]
        _require_removable(self, file_ids)
        remove_items(self.album, file_ids)


@extend_schema(tags=["Photos - Albums"])
class AlbumItemMoveView(AlbumContextMixin, GenericAPIView):
    serializer_class = AlbumItemMoveSerializer
    album_action = "reorder"

    @extend_schema(
        summary="Move photos within an album sorted by hand",
        description=(
            "The photos named, in that order, go right `before` or right "
            "`after` another photo of the album, or to its end when neither "
            "is given. Relative, so an album of any size is reordered without "
            "sending its whole order."
        ),
        responses={204: None},
    )
    def post(self, request, *args, **kwargs):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        anchors = {key: data[key] for key in ("before", "after") if key in data}
        named = {*data["uuids"], *anchors.values()}
        seen = visible_item_ids(request.user, self.album, named)
        unknown = serializers.PrimaryKeyRelatedField.default_error_messages[
            "does_not_exist"
        ]
        refused = {}
        missing = [uuid for uuid in data["uuids"] if uuid not in seen]
        if missing:
            refused["uuids"] = [unknown.format(pk_value=uuid) for uuid in missing]
        for key, anchor in anchors.items():
            if anchor not in seen:
                refused[key] = [unknown.format(pk_value=anchor)]
            elif anchor in data["uuids"]:
                refused[key] = [_("A photo cannot be moved next to itself.")]
        if refused:
            raise ValidationError(refused)
        try:
            move_items(self.album, data["uuids"], **anchors)
        except ValueError:
            # An item taken out of the album since it was checked.
            raise ValidationError(
                {"uuids": [_("Only photos of the album can be moved.")]}
            ) from None
        return Response(status=status.HTTP_204_NO_CONTENT)
