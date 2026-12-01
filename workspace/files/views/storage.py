"""What takes up space, and bringing a folder back in line with its storage."""

import logging

from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.logging import scrub

from ..models import File
from ..queries import FilePermission
from ..serializers import (
    StorageQuerySerializer,
    StorageSerializer,
    SyncResultSerializer,
)
from ..services import disk_sync
from ..services.storage_analysis import analyze_storage
from .context import NodeMixin

logger = logging.getLogger(__name__)


def _analysis(request, folder=None):
    query = StorageQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    asked = query.validated_data
    result = analyze_storage(
        request.user, folder, category=asked.get("category"), query=asked.get("q")
    )
    return Response(StorageSerializer(result).data)


def _synced(result, where):
    for error in result.errors:
        logger.warning("sync %s: %s", scrub(where), scrub(error))
    return Response(
        SyncResultSerializer(
            {**result.counts(), "error_count": len(result.errors)}
        ).data
    )


@extend_schema(tags=["Files - Storage"])
class StorageView(APIView):
    @extend_schema(
        operation_id="api_v1_files_root_storage_retrieve",
        summary="What takes up space in the caller's personal files",
        description=(
            "By category and by top-level folder, with the largest files, "
            "the groups of duplicates and the trash."
        ),
        parameters=[StorageQuerySerializer],
        responses={200: StorageSerializer},
    )
    def get(self, request):
        return _analysis(request)


@extend_schema(tags=["Files - Storage"])
class FolderStorageView(NodeMixin, APIView):
    @extend_schema(
        summary="What takes up space in a folder",
        description=(
            "The same breakdown, for everything below one folder. A group's "
            "root folder also reports the group's trash."
        ),
        parameters=[StorageQuerySerializer],
        responses={200: StorageSerializer},
    )
    def get(self, request, uuid):
        if self.node.node_type != File.NodeType.FOLDER:
            raise ValidationError({"detail": _("Storage analysis applies to folders.")})
        return _analysis(request, self.node)


@extend_schema(tags=["Files - Storage"])
class SyncView(APIView):
    @extend_schema(
        operation_id="api_v1_files_root_sync_create",
        summary="Bring the caller's root in line with its storage",
        description=(
            "Adds what the storage holds at the root of their personal files "
            "and the database does not know, and trashes what the database "
            "names and the storage lost."
        ),
        request=None,
        responses={200: SyncResultSerializer},
    )
    def post(self, request):
        return _synced(disk_sync.sync_folder_level(request.user, log=logger), "root")


@extend_schema(tags=["Files - Storage"])
class FolderSyncView(NodeMixin, APIView):
    @extend_schema(
        summary="Bring a folder in line with its storage",
        description="What sits right below it, in the caller's personal files.",
        request=None,
        responses={200: SyncResultSerializer},
    )
    def post(self, request, uuid):
        folder = self.node
        if self.permission < FilePermission.EDIT:
            raise PermissionDenied()
        if folder.node_type != File.NodeType.FOLDER:
            raise ValidationError({"detail": _("Only folders can be synced.")})
        try:
            result = disk_sync.sync_folder_level(request.user, folder, log=logger)
        except disk_sync.NotPersonalFolder:
            raise ValidationError({"detail": disk_sync.NOT_PERSONAL_FOLDER}) from None
        return _synced(result, f"folder {uuid}")
