"""Folders, the only structure a vault has.

Deleting one moves entries: VaultEntry.folder is RESTRICT, and the folder is
inside each entry's signature, so the entries of the whole subtree have to
arrive re-signed with no folder. That is the batch. A folder no entry sits
under needs no signature, and a plain DELETE takes it.
"""

from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import GenericAPIView, ListAPIView
from rest_framework.response import Response

from workspace.common.views import BatchView

from ..filters import FolderFilter
from ..models import VaultFolder
from ..queries import accessible_folders_q
from ..serializers import (
    ResignedEntriesSerializer,
    VaultFolderCreateSerializer,
    VaultFolderSerializer,
    VaultFolderUpdateSerializer,
)
from ..services.folders import create_folder, update_folder
from ..services.removals import delete_folders, delete_unused_folder
from .context import (
    VaultApiMixin,
    named_vault,
    refusals,
    removal_refusals,
    require_identity,
    resigned_entries,
)


class _FolderView(VaultApiMixin, GenericAPIView):
    queryset = VaultFolder.objects.none()
    serializer_class = VaultFolderSerializer
    lookup_field = "uuid"
    # Small by nature: the tree of the vaults one person opens.
    pagination_class = None

    def get_queryset(self):
        return (
            VaultFolder.objects.filter(accessible_folders_q(self.request.user))
            .select_related("vault")
            .order_by("position", "created_at", "uuid")
        )


@extend_schema(tags=["Vault"])
@extend_schema_view(
    get=extend_schema(
        summary="List folders",
        description="The whole tree, flat: each folder names its parent.",
    )
)
class FolderListView(_FolderView, ListAPIView):
    filterset_class = FolderFilter

    @extend_schema(
        summary="Create a folder",
        request=VaultFolderCreateSerializer,
        responses={201: VaultFolderSerializer},
    )
    @sensitive_variables()
    def post(self, request):
        identity = require_identity(request.user)
        body = VaultFolderCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        vault = named_vault(request.user, data["vault"])
        with refusals():
            folder = create_folder(request.user, identity, vault, data)
        return Response(
            self.get_serializer(folder).data, status=status.HTTP_201_CREATED
        )


@extend_schema(tags=["Vault"])
class FolderDetailView(_FolderView):
    @extend_schema(summary="Read a folder")
    @sensitive_variables()
    def get(self, request, uuid):
        return Response(self.get_serializer(self.get_object()).data)

    @extend_schema(
        summary="Rename, move or reposition a folder",
        description=(
            "The fields that change, `expected_sig` (the signature the folder "
            "was read with) and `metadata_sig` (its signature as it will be "
            "stored). 409 when the folder changed since it was read."
        ),
        request=VaultFolderUpdateSerializer,
        responses={200: VaultFolderSerializer},
    )
    @sensitive_variables()
    def patch(self, request, uuid):
        folder = self.get_object()
        body = VaultFolderUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        changes = dict(body.validated_data)
        signature = changes.pop("metadata_sig")
        expected = changes.pop("expected_sig")
        identity = require_identity(request.user)
        with refusals(self.get_object):
            update_folder(request.user, identity, folder, changes, signature, expected)
        return Response(self.get_serializer(folder).data)

    @extend_schema(
        summary="Delete a folder no entry sits under",
        description=(
            "With its subfolders. 409 while an entry, trashed ones included, "
            "sits in one of them: those are deleted through the batch, which "
            "carries the entries re-signed."
        ),
        responses={204: None},
    )
    def delete(self, request, uuid):
        folder = self.get_object()
        require_identity(request.user)
        with removal_refusals(_("The folder still holds entries."), self.get_object):
            delete_unused_folder(folder)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=["Vault"],
    summary="Delete folders, moving their entries to the root of the vault",
    description=(
        "`uuids` names every folder that goes, subfolders included. `data` "
        "carries every entry of those folders, trashed ones included, signed "
        "as it will be stored: with no folder. All of it lands, or none."
    ),
)
class FolderBatchView(VaultApiMixin, BatchView):
    queryset = VaultFolder.objects.none()
    serializer_class = VaultFolderSerializer
    batch_name = "VaultFolder"
    batch_actions = {"delete": ResignedEntriesSerializer}

    def get_queryset(self):
        return VaultFolder.objects.filter(accessible_folders_q(self.request.user))

    @sensitive_variables()
    def perform_delete(self, rows, data):
        identity = require_identity(self.request.user)
        with removal_refusals(_("The entries sent are not those of these folders.")):
            delete_folders(identity, rows, resigned_entries(data))
