"""The folder the photos imported from the Photos page go to."""

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from workspace.common.serializers import UuidListSerializer

from ..serializers import ImportFolderChoiceSerializer, ImportFolderSerializer
from ..services.import_by_date import MAX_FILES, importable_files
from ..services.import_folder import (
    choose_import_folder,
    ensure_import_folder,
    import_folder,
    import_folder_data,
    writable_folder,
)
from ..services.preferences import import_by_date
from ..tasks import file_imports_by_date


class _ImportFolderView(GenericAPIView):
    serializer_class = ImportFolderSerializer
    pagination_class = None

    def answer(self, folder):
        data = import_folder_data(self.request.user, folder)
        return Response(self.get_serializer(data).data)


@extend_schema(tags=["Photos - Import"])
class ImportFolderView(_ImportFolderView):
    @extend_schema(
        summary="Get the import folder",
        description=(
            "The folder the Photos page imports into. `folder` is null while "
            "the default one has not been created yet."
        ),
    )
    def get(self, request):
        return self.answer(import_folder(request.user))

    @extend_schema(
        summary="Choose the import folder", request=ImportFolderChoiceSerializer
    )
    def put(self, request):
        body = ImportFolderChoiceSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        folder = writable_folder(request.user, body.validated_data["folder"])
        if folder is None:
            # A folder the caller cannot write into reads like an unknown one.
            unknown = serializers.PrimaryKeyRelatedField.default_error_messages[
                "does_not_exist"
            ]
            raise ValidationError(
                {"folder": [unknown.format(pk_value=body.validated_data["folder"])]}
            )
        choose_import_folder(request.user, folder)
        return self.answer(folder)


@extend_schema(tags=["Photos - Import"])
class ImportFolderEnsureView(_ImportFolderView):
    @extend_schema(
        summary="Get the import folder, creating the default one when missing",
        description="What an upload asks before it starts.",
        request=None,
    )
    def post(self, request):
        return self.answer(ensure_import_folder(request.user))


class _ImportedFilesSerializer(UuidListSerializer):
    uuids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, max_length=MAX_FILES
    )


@extend_schema(tags=["Photos - Import"])
class ImportFolderSortView(GenericAPIView):
    serializer_class = _ImportedFilesSerializer

    @extend_schema(
        summary="Sort imported files by date",
        description=(
            "Files the Photos page just uploaded to the import folder. With the "
            "`import_by_date` preference on, each one moves to a `YYYY/MM` "
            "folder of the import folder after the day it was taken, in the "
            "background. A file no longer at the top of the import folder, "
            "or that is not the caller's, is left alone."
        ),
        responses={202: None},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        if import_by_date(request.user):
            files = [
                str(pk)
                for pk in importable_files(
                    request.user, body.validated_data["uuids"]
                ).values_list("uuid", flat=True)
            ]
            if files:
                user_id = request.user.pk
                transaction.on_commit(
                    lambda: file_imports_by_date.delay(user_id, files)
                )
        return Response(status=status.HTTP_202_ACCEPTED)
