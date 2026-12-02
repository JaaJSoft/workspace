import logging

from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.exceptions import BadGateway

from ..filters import FolderFilter
from ..models import MailFolder
from ..queries import user_folders
from ..serializers import MailFolderSerializer
from ..services.folder_changes import (
    FolderRefused,
    ServerRefused,
    add_folder,
    change_folder,
    remove_folder,
)
from ..services.triage import mark_folder_read

logger = logging.getLogger(__name__)


def _folders(user):
    return (
        user_folders(user)
        .select_related("account", "alias_of")
        .prefetch_related("aliases")
        .order_by("account__email", "name")
    )


def _refused(run, *args):
    """Run a folder change, its refusals turned into the answers of the API."""
    try:
        return run(*args)
    except FolderRefused as refusal:
        key = refusal.field or "detail"
        reason = str(refusal.reason)
        raise ValidationError(
            {key: reason if refusal.field is None else [reason]}
        ) from None
    except ServerRefused as refusal:
        raise BadGateway(refusal.reason) from None


@extend_schema(tags=["Mail - Folders & Labels"])
@extend_schema_view(
    get=extend_schema(
        summary="List the folders of the caller's accounts",
        description="Hidden folders and merged ones are left out unless asked for.",
    ),
    post=extend_schema(
        summary="Create a folder",
        description="On the server of its account, under `parent` when given.",
    ),
)
class MailFolderListView(ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailFolder.objects.none()
    serializer_class = MailFolderSerializer
    filterset_class = FolderFilter
    pagination_class = None

    def get_queryset(self):
        return _folders(self.request.user)

    def perform_create(self, serializer):
        values = serializer.validated_data
        folder = _refused(add_folder, values["account"], values)
        serializer.instance = _folders(self.request.user).get(pk=folder.pk)


@extend_schema(tags=["Mail - Folders & Labels"])
@extend_schema_view(
    get=extend_schema(summary="Get a folder"),
    patch=extend_schema(
        summary="Change a folder",
        description=(
            "`display_name` renames it and `parent` moves it, both on the "
            "server. `alias_of` merges it into another folder of its account, "
            "or detaches it when null. The rest is kept here only."
        ),
    ),
    delete=extend_schema(
        summary="Delete a folder", description="On the server, messages included."
    ),
)
class MailFolderDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailFolder.objects.none()
    serializer_class = MailFolderSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _folders(self.request.user)

    def perform_update(self, serializer):
        folder = _refused(change_folder, serializer.instance, serializer.validated_data)
        serializer.instance = self.get_queryset().get(pk=folder.pk)

    def perform_destroy(self, folder):
        _refused(remove_folder, folder)


@extend_schema(tags=["Mail - Folders & Labels"])
class MailFolderMarkReadView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailFolder.objects.none()
    lookup_field = "uuid"

    def get_queryset(self):
        return user_folders(self.request.user).select_related("account")

    @extend_schema(
        summary="Mark every message of a folder as read",
        description=(
            "And of the folders merged into it. A mailbox whose server "
            "refuses the flag keeps its messages unread, which the 502 says; "
            "those of the other mailboxes are read."
        ),
        request=None,
        responses={
            204: None,
            502: OpenApiResponse(
                description="Refused by the server of a mailbox: its messages stay unread."
            ),
        },
    )
    def post(self, request, uuid):
        _updated, synced = mark_folder_read(self.get_object())
        if not synced:
            raise BadGateway(
                _(
                    "The mail server refused to mark these messages read. "
                    "Try again later."
                )
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
