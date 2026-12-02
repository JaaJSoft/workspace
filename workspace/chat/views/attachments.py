import logging

from django.core.files.base import File as DjangoFile
from django.core.files.storage import default_storage
from django.http import Http404
from django.utils.translation import gettext
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.cache import cached, invalidate_tags
from workspace.common.http_ranges import serve_with_ranges
from workspace.common.logging import scrub
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import unreachable

from ..filters import AttachmentFilter
from ..models import MessageAttachment
from ..serializers import AttachmentSerializer, SaveToFilesSerializer
from ..services.conversations import get_active_membership, user_conversation_ids
from .context import ConversationMixin

logger = logging.getLogger(__name__)


@cached(
    key=lambda attachment_id: f"att:meta:{attachment_id}",
    ttl=60,
    tags=lambda attachment_id: [f"att:{attachment_id}"],
)
def _get_attachment_meta_db(attachment_id):
    """Fetch immutable attachment metadata. Cached per attachment, not per user.

    Returns the raw row dict (or None). Callers must check authorisation
    separately - membership is mutable and must NOT be memoised here.
    """
    return (
        MessageAttachment.objects.filter(uuid=attachment_id)
        .values("file", "mime_type", "original_name", "message__conversation_id")
        .first()
    )


def _get_attachment_meta(user, attachment_id):
    """Return ``{file, mime, name}`` for an attachment the user can access, else None.

    Both "not found" and "not a member" collapse into ``None`` - callers return 404
    in both cases so we don't leak which attachments exist to outsiders.
    """
    row = _get_attachment_meta_db(attachment_id)
    if row is None or not get_active_membership(user, row["message__conversation_id"]):
        return None
    return {
        "file": row["file"],
        "mime": row["mime_type"],
        "name": row["original_name"],
    }


def _attachment_size(fh):
    """Read the size of an open file handle via seek/tell, then rewind."""
    fh.seek(0, 2)
    size = fh.tell()
    fh.seek(0)
    return size


def _reachable_attachments(user):
    """The attachments of the live messages of the conversations *user* is in."""
    return MessageAttachment.objects.filter(
        message__conversation_id__in=user_conversation_ids(user),
        message__deleted_at__isnull=True,
    ).select_related("message__author")


@extend_schema(tags=["Chat - Attachments"])
@extend_schema_view(
    get=extend_schema(
        summary="List the attachments of a conversation",
        description="Newest first.",
    )
)
class AttachmentListView(CacheControlMixin, ConversationMixin, ListAPIView):
    queryset = MessageAttachment.objects.none()
    serializer_class = AttachmentSerializer
    filterset_class = AttachmentFilter

    def get_queryset(self):
        return (
            _reachable_attachments(self.request.user)
            .filter(message__conversation_id=self.conversation_uuid)
            .order_by("-created_at", "-uuid")
        )


@extend_schema(tags=["Chat - Attachments"])
@extend_schema_view(get=extend_schema(summary="Get an attachment"))
class AttachmentDetailView(RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MessageAttachment.objects.none()
    serializer_class = AttachmentSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return _reachable_attachments(self.request.user)


class _AttachmentBytesView(APIView):
    """The bytes of an attachment, with range support for media players."""

    permission_classes = [IsAuthenticated]
    as_download = False

    def get(self, request, uuid):
        meta = _get_attachment_meta(request.user, uuid)
        if meta is None:
            raise Http404
        try:
            fh = default_storage.open(meta["file"], "rb")
        except FileNotFoundError, OSError:
            invalidate_tags(f"att:{uuid}")
            raise Http404 from None
        name = {
            "attachment_filename" if self.as_download else "inline_filename": meta[
                "name"
            ]
        }
        return serve_with_ranges(
            request,
            file_handle=fh,
            file_size=_attachment_size(fh),
            content_type=meta["mime"],
            cache_control="private, max-age=604800, immutable",
            **name,
        )


_BYTES = {200: OpenApiResponse(description="The bytes of the attachment.")}


@extend_schema(tags=["Chat - Attachments"])
@extend_schema_view(
    get=extend_schema(summary="Read an attachment in place", responses=_BYTES)
)
class AttachmentContentView(_AttachmentBytesView):
    pass


@extend_schema(tags=["Chat - Attachments"])
@extend_schema_view(
    get=extend_schema(summary="Download an attachment", responses=_BYTES)
)
class AttachmentDownloadView(_AttachmentBytesView):
    as_download = True


@extend_schema(tags=["Chat - Attachments"])
class AttachmentSaveToFilesView(APIView):
    permission_classes = [IsAuthenticated]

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

        attachment = _reachable_attachments(request.user).filter(pk=uuid).first()
        if attachment is None:
            raise NotFound(gettext("Attachment not found."))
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
                raise unreachable("folder")

        # Only the opening of the source blob is guarded: a vanished blob is
        # the attachment missing. A storage failure while writing the copy
        # must surface as a 5xx, and a quota refusal answers 413 on its own.
        try:
            source = attachment.file.open("rb")
        except FileNotFoundError, OSError:
            logger.warning(
                "Chat attachment blob missing for %s", scrub(attachment.file.name)
            )
            raise NotFound(gettext("Attachment not found.")) from None
        # Wrapped in a plain File so the copy gets a storage path of its own:
        # a FieldFile assigned as it is would leave both rows on one blob.
        with source as stream:
            file_obj = tree.create_file(
                owner=request.user,
                name=attachment.original_name,
                parent=parent,
                content=DjangoFile(stream, name=attachment.original_name),
                mime_type=attachment.mime_type,
                # The stored mime type is the detected container (video/webm
                # for a voice message), so the pin cannot be derived again
                # here - carry the source's over.
                viewer=attachment.viewer,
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
