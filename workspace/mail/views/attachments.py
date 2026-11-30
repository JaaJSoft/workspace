import logging

from django.core.files.base import File as DjangoFile
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.http_ranges import serve_with_ranges
from workspace.common.logging import scrub

from ..models import MailAttachment
from ..queries import user_account_ids
from ..serializers import SaveAttachmentToFilesSerializer

logger = logging.getLogger(__name__)


@extend_schema(tags=["Mail - Messages"])
class MailAttachmentDownloadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Download an attachment")
    def get(self, request, uuid):
        try:
            attachment = MailAttachment.objects.select_related(
                "message__account",
            ).get(
                uuid=uuid,
                message__account_id__in=user_account_ids(request.user),
            )
        except MailAttachment.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        # A vanished blob (storage cleanup, migration, manual deletion) would
        # otherwise propagate as a bare 500. 404 is more truthful and mirrors
        # MailAttachmentSaveToFilesView below.
        try:
            src = attachment.content.open("rb")
        except FileNotFoundError:
            return Response(status=status.HTTP_404_NOT_FOUND)

        size = attachment.size or getattr(src, "size", 0)
        if not size:
            src.seek(0, 2)
            size = src.tell()
            src.seek(0)
        # Range support lets download managers resume an interrupted save and
        # lets the browser stream a previewable attachment (PDF, video, etc.).
        return serve_with_ranges(
            request,
            file_handle=src,
            file_size=size,
            content_type=attachment.content_type,
            attachment_filename=attachment.filename,
            cache_control="private, max-age=2592000, immutable",
        )


@extend_schema(tags=["Mail - Messages"])
class MailAttachmentSaveToFilesView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Copy a mail attachment into the caller's files",
        request=SaveAttachmentToFilesSerializer,
        responses={201: OpenApiResponse(description="The file created.")},
    )
    def post(self, request, uuid):
        from workspace.files.models import File
        from workspace.files.queries import annotate_for_serializer
        from workspace.files.serializers import FileSerializer
        from workspace.files.services import tree

        try:
            attachment = MailAttachment.objects.select_related(
                "message__account",
            ).get(
                uuid=uuid,
                message__account_id__in=user_account_ids(request.user),
            )
        except MailAttachment.DoesNotExist:
            return Response(
                {"detail": _("Attachment not found.")},
                status=status.HTTP_404_NOT_FOUND,
            )
        body = SaveAttachmentToFilesSerializer(
            data=request.data, context={"request": request}
        )
        body.is_valid(raise_exception=True)

        # Only a vanished source blob is the attachment missing. Any other
        # storage failure, opening the source or writing the copy, surfaces as
        # a 5xx, and a quota refusal answers 413 on its own.
        try:
            source = attachment.content.open("rb")
        except FileNotFoundError:
            logger.warning(
                "Mail attachment blob missing for %s",
                scrub(attachment.content.name or attachment.filename),
            )
            return Response(
                {"detail": _("Attachment not found.")},
                status=status.HTTP_404_NOT_FOUND,
            )
        except OSError:
            logger.exception(
                "Could not open mail attachment %s",
                scrub(attachment.content.name or attachment.filename),
            )
            raise
        # Wrapped in a plain File so the copy gets a storage path of its own:
        # a FieldFile assigned as it is would leave both rows on one blob.
        with source as stream:
            file_obj = tree.create_file(
                owner=request.user,
                name=attachment.filename,
                parent=body.validated_data["folder"],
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
