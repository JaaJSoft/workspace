"""The library itself: the photos and videos the caller can open, read with
what the library knows of them, and the corrections of their date and place.

A media is a file: its uuid is the file's, its bytes are served by Files. What
the caller hid from their library is left out of a list unless asked for.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import GenericAPIView, ListAPIView, RetrieveUpdateAPIView
from rest_framework.response import Response

from workspace.common.views import BatchView
from workspace.files.models import File
from workspace.files.queries import get_permission, get_permissions_bulk
from workspace.files.services.scanning.policy import exclude_blocked
from workspace.files.services.tags import viewer_file_tags
from workspace.users.services.settings import get_user_timezone

from ..filters import MediaFilter, listed_media
from ..queries import media_among, with_hidden_flag
from ..serializers import (
    MAP_COLUMNS,
    CaptureEditSerializer,
    MediaMapSerializer,
    MediaSerializer,
)
from ..services import capture_details
from ..services.library_map import map_points
from ..services.timeline import with_timeline_fields
from .context import named_rows, require_map

NEWEST_FIRST = (F("media_item__taken_at").desc(nulls_last=True), "-created_at", "-uuid")


def _rows(user, media):
    return (
        with_timeline_fields(media, user)
        .select_related("owner", "group")
        .prefetch_related(viewer_file_tags(user))
        .order_by(*NEWEST_FIRST)
    )


def answered_media(user, pks):
    """The media *pks* ready for ``MediaSerializer``, for a caller that has
    checked *user* can open each of them. A quarantined one is left out, as
    every read of the library leaves it out."""
    media = exclude_blocked(File.objects.filter(pk__in=pks, media_item__isnull=False))
    return _rows(user, with_hidden_flag(user, media))


def _require_correctable(files, permissions):
    """Correcting a date or a place changes what everyone sees: it takes edit
    rights on every file, and nothing changes when one is refused."""
    if not all(
        capture_details.can_edit_capture_details(f, permissions[f.pk]) for f in files
    ):
        raise PermissionDenied(_("One or more photos cannot be corrected."))


@extend_schema(tags=["Photos - Library"])
@extend_schema_view(
    get=extend_schema(
        summary="List the photos and videos the caller can open",
        description=(
            "The most recently taken first, undated ones last. What the "
            "caller hid from their library is left out unless asked for."
        ),
    )
)
class MediaListView(ListAPIView):
    queryset = File.objects.none()
    serializer_class = MediaSerializer
    filterset_class = MediaFilter

    def get_queryset(self):
        return _rows(self.request.user, listed_media(self.request))


@extend_schema(tags=["Photos - Library"])
@extend_schema_view(
    get=extend_schema(summary="Get a photo or a video"),
    patch=extend_schema(
        summary="Correct the date or the place of a photo",
        description=(
            "For everyone who can open it, and it survives the file being read "
            "again or renamed. `taken_at` null hands the date back to the "
            "file; `latitude` and `longitude` go together, null for both "
            "removes the place. Needs edit rights on the file."
        ),
    ),
)
class MediaDetailView(RetrieveUpdateAPIView):
    queryset = File.objects.none()
    serializer_class = MediaSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        return _rows(user, media_among(user, [self.kwargs["uuid"]]))

    def perform_update(self, serializer):
        user = self.request.user
        media = serializer.instance
        _require_correctable([media], {media.pk: get_permission(user, media)})
        changes = serializer.validated_data.get("media_item", {})
        # The date and the place together or neither.
        with transaction.atomic():
            if "taken_at" in changes:
                taken_at = changes["taken_at"]
                if taken_at is None:
                    capture_details.restore_from_file([media.pk], taken_at=True)
                else:
                    tz = get_user_timezone(user)
                    local = taken_at.astimezone(tz)
                    capture_details.set_taken_at(
                        [media.pk], local.date(), local.time(), tz
                    )
            if "latitude" in changes:
                capture_details.set_location(
                    [media.pk], changes["latitude"], changes["longitude"]
                )
        serializer.instance = self.get_queryset().get(pk=media.pk)


@extend_schema(tags=["Photos - Library"])
class MediaBatchView(BatchView):
    """Correct when and where a selection of photos and videos was taken.

    For everyone who can open them. Needs edit rights on every file: nothing
    changes when one of them is refused.
    """

    queryset = File.objects.none()
    serializer_class = MediaSerializer
    batch_name = "Media"
    batch_actions = {"edit": CaptureEditSerializer}

    def get_rows(self, uuids):
        return named_rows(media_among(self.request.user, uuids), uuids)

    def perform_edit(self, files, data):
        user = self.request.user
        _require_correctable(files, get_permissions_bulk(user, files))
        file_ids = [f.pk for f in files]
        match data.get("date_mode"):
            case "shift":
                capture_details.shift_taken_at(
                    file_ids, timedelta(minutes=data["shift_minutes"])
                )
            case "set":
                capture_details.set_taken_at(
                    file_ids, data["date"], data.get("time"), get_user_timezone(user)
                )
            case "restore":
                capture_details.restore_from_file(file_ids, taken_at=True)
        match data.get("location_mode"):
            case "set":
                capture_details.set_location(
                    file_ids, data["latitude"], data["longitude"]
                )
            case "clear":
                capture_details.set_location(file_ids, None, None)
            case "restore":
                capture_details.restore_from_file(file_ids, location=True)
        found = answered_media(user, file_ids).in_bulk()
        return [found[pk] for pk in file_ids if pk in found]


@extend_schema(tags=["Photos - Library"])
class MediaMapView(GenericAPIView):
    """Every located photo of a list at once, for a map to group by what
    crowds on screen. A computed view, never paged: each point is a list,
    so a library of tens of thousands of photos stays a small download.
    """

    queryset = File.objects.none()
    serializer_class = MediaMapSerializer
    filterset_class = MediaFilter
    pagination_class = None

    def get_queryset(self):
        return listed_media(self.request)

    @extend_schema(
        summary="The located photos and videos of a list, as points",
        description=(
            "Takes the filters of the list. 503 when the server offers no map."
        ),
    )
    def get(self, request):
        require_map()
        files = self.filter_queryset(self.get_queryset()).order_by()
        points = map_points(files, get_user_timezone(request.user))
        return Response(
            self.get_serializer({"columns": MAP_COLUMNS, "points": points}).data
        )
