"""Hiding photos, videos and folders from the caller's library.

Hiding is the caller's own business: it never touches the file, nor what
anyone else's library shows. A folder hides everything under it.
"""

from django.http import Http404
from drf_spectacular.utils import (
    PolymorphicProxySerializer,
    extend_schema,
    extend_schema_view,
)
from rest_framework.generics import ListAPIView

from workspace.common.views import BatchView, LinkView
from workspace.files.models import File

from ..filters import HiddenFilter
from ..models import HiddenFile
from ..queries import hidden_entries, hideable_among
from ..serializers import HiddenSerializer, MediaSerializer
from ..services.hidden import hide_files, unhide_files
from .context import named_rows
from .media import answered_media


@extend_schema(tags=["Photos - Hidden"])
@extend_schema_view(
    get=extend_schema(
        summary="List what the caller hid from their library",
        description="Photos, videos and folders, by path.",
    )
)
class HiddenListView(ListAPIView):
    queryset = HiddenFile.objects.none()
    serializer_class = HiddenSerializer
    filterset_class = HiddenFilter

    def get_queryset(self):
        return hidden_entries(self.request.user)


@extend_schema(tags=["Photos - Hidden"])
@extend_schema_view(
    put=extend_schema(
        summary="Hide a photo or a folder",
        description=(
            "A photo or a video the caller can open, or a folder of their own "
            "or of their groups, which hides everything under it."
        ),
    ),
    delete=extend_schema(
        summary="Bring a photo or a folder back into the library",
        description=(
            "A photo under a folder that is still hidden stays out of the "
            "library until that folder is brought back."
        ),
    ),
)
class HiddenView(LinkView):
    queryset = File.objects.none()
    lookup_field = "uuid"

    def get_object(self):
        hideable = hideable_among(self.request.user, [self.kwargs["uuid"]])
        if not hideable:
            raise Http404
        return hideable[0]

    def perform_link(self, file_obj, data):
        hide_files(self.request.user, [file_obj])

    def perform_unlink(self, file_obj):
        unhide_files(self.request.user, [file_obj.pk])


@extend_schema(tags=["Photos - Hidden"])
@extend_schema_view(
    post=extend_schema(
        responses={
            200: PolymorphicProxySerializer(
                component_name="HiddenBatchAnswer",
                serializers=[HiddenSerializer, MediaSerializer],
                resource_type_field_name=None,
                many=True,
            )
        }
    )
)
class HiddenBatchView(BatchView):
    """Hide a selection of photos and folders, or bring one back.

    `hide` answers what is now hidden; one already hidden is among them.
    `unhide` answers the photos and videos named as the library now reads
    them: one under a folder still hidden stays `is_hidden`. A folder is no
    photo, and is left out of that answer.
    """

    queryset = File.objects.none()
    serializer_class = HiddenSerializer
    batch_name = "Hidden"
    batch_actions = {"hide": None, "unhide": None}

    def get_rows(self, uuids):
        return named_rows(hideable_among(self.request.user, uuids), uuids)

    def get_serializer_class(self):
        if self.request.data.get("action") == "unhide":
            return MediaSerializer
        return HiddenSerializer

    def perform_hide(self, files, data):
        user = self.request.user
        hide_files(user, files)
        entries = hidden_entries(user, files=[f.pk for f in files])
        found = {entry.file_id: entry for entry in entries}
        return [found[f.pk] for f in files if f.pk in found]

    def perform_unhide(self, files, data):
        user = self.request.user
        unhide_files(user, [f.pk for f in files])
        media = [f.pk for f in files if f.node_type == File.NodeType.FILE]
        found = answered_media(user, media).in_bulk()
        return [found[pk] for pk in media if pk in found]
