import logging

from django.core.files.base import File as DjangoFile
from django.http import Http404
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import GenericAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.http_ranges import serve_with_ranges
from workspace.common.logging import scrub
from workspace.files.serializers_save import SaveToFilesSerializer

from ..models import MailAttachment
from ..queries import user_attachments
from ..serializers import MailAttachmentSerializer
from .context import unknown

logger = logging.getLogger(__name__)

_BYTES = {(200, "application/octet-stream"): bytes}


class _AttachmentView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailAttachment.objects.none()
    serializer_class = MailAttachmentSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_attachments(self.request.user)


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(get=extend_schema(summary="Get an attachment"))
class MailAttachmentDetailView(_AttachmentView, RetrieveAPIView):
    pass


class _AttachmentBytesView(_AttachmentView):
    as_download = False

    def get(self, request, uuid):
        attachment = self.get_object()
        # A vanished blob (storage cleanup, migration, manual deletion) is the
        # attachment missing, not a failure of the server.
        try:
            source = attachment.content.open("rb")
        except FileNotFoundError, OSError:
            raise Http404 from None

        size = attachment.size or getattr(source, "size", 0)
        if not size:
            source.seek(0, 2)
            size = source.tell()
            source.seek(0)
        name = {
            "attachment_filename" if self.as_download else "inline_filename": (
                attachment.filename
            )
        }
        # Range support lets download managers resume an interrupted save and
        # lets the browser stream a previewable attachment (PDF, video, etc.).
        return serve_with_ranges(
            request,
            file_handle=source,
            file_size=size,
            content_type=attachment.content_type,
            cache_control="private, max-age=2592000, immutable",
            **name,
        )


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    get=extend_schema(
        summary="Read an attachment",
        description="Its bytes, for showing in place. Takes a `Range` header.",
        responses=_BYTES,
    )
)
class MailAttachmentContentView(_AttachmentBytesView):
    pass


@extend_schema(tags=["Mail - Messages"])
@extend_schema_view(
    get=extend_schema(summary="Download an attachment", responses=_BYTES)
)
class MailAttachmentDownloadView(_AttachmentBytesView):
    as_download = True


@extend_schema(tags=["Mail - Messages"])
class MailAttachmentSaveToFilesView(_AttachmentView):
    @extend_schema(
        summary="Copy an attachment into the caller's files",
        request=SaveToFilesSerializer,
        responses={201: OpenApiResponse(description="The file created.")},
    )
    def post(self, request, uuid):
        from workspace.files.models import File
        from workspace.files.queries import (
            accessible_files_q,
            annotate_for_serializer,
            can_create_in,
        )
        from workspace.files.serializers import FileSerializer
        from workspace.files.services import tree

        attachment = self.get_object()
        body = SaveToFilesSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        parent = None
        folder = body.validated_data["folder"]
        if folder is not None:
            parent = File.objects.filter(
                accessible_files_q(request.user), uuid=folder
            ).first()
            # A folder the user may not write into answers like a missing one.
            if parent is None or not can_create_in(request.user, parent):
                raise unknown(folder, "folder")

        # Only the opening of the source blob is guarded: a vanished blob is
        # the attachment missing. A storage failure while writing the copy
        # must surface as a 5xx, and a quota refusal answers 413 on its own.
        try:
            source = attachment.content.open("rb")
        except FileNotFoundError, OSError:
            logger.warning(
                "Mail attachment blob missing for %s",
                scrub(attachment.content.name or attachment.filename),
            )
            raise Http404 from None
        # Wrapped in a plain File so the copy gets a storage path of its own:
        # a FieldFile assigned as it is would leave both rows on one blob.
        with source as stream:
            file_obj = tree.create_file(
                owner=request.user,
                name=attachment.filename,
                parent=parent,
                content=DjangoFile(stream, name=attachment.filename),
                mime_type=attachment.content_type,
                acting_user=request.user,
                # Saved twice, or over a file of that name: both are kept.
                keep_both=True,
            )
        saved = annotate_for_serializer(
            File.objects.filter(pk=file_obj.pk), request.user
        ).get()
        return Response(
            FileSerializer(saved, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )
