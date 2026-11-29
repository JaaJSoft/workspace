import logging

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponse
from django.utils.translation import gettext as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from workspace.common.exceptions import Conflict
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import AvatarUploadSerializer

from ..models import Conversation, ConversationMember
from ..services import avatar as group_avatar_service
from ..services.conversations import get_conversation_role

logger = logging.getLogger(__name__)


@extend_schema(tags=["Chat - Conversations"])
class ConversationAvatarView(CacheControlMixin, GenericAPIView):
    """A group's picture: read by anyone holding its address, like a user's
    avatar, and written by the group's admins.

    Cache 5 min hot, then 24 h of stale-while-revalidate: the browser paints
    the cached copy at once and fetches again in the background. The ETag
    makes that a cheap 304.
    """

    serializer_class = AvatarUploadSerializer
    parser_classes = [MultiPartParser]
    cache_max_age = 300
    cache_stale_while_revalidate = 86400

    def get_permissions(self):
        return [AllowAny() if self.request.method == "GET" else IsAuthenticated()]

    @extend_schema(
        summary="Get a group's avatar",
        responses={
            (200, "image/webp"): OpenApiTypes.BINARY,
            304: OpenApiResponse(description="Not modified"),
            404: OpenApiResponse(description="No avatar"),
        },
    )
    def get(self, request, conversation_uuid):
        path = group_avatar_service.get_group_avatar_path(conversation_uuid)
        etag = group_avatar_service.get_group_avatar_etag(conversation_uuid)
        if etag:
            if_none_match = request.META.get("HTTP_IF_NONE_MATCH")
            if if_none_match and if_none_match.strip('"') == etag:
                response = HttpResponse(status=304)
                response["ETag"] = f'"{etag}"'
                return response
        # Opened without asking first whether it exists: the storage raising
        # on a missing file leaves no gap between the question and the read.
        try:
            avatar_file = default_storage.open(path, "rb")
        except FileNotFoundError, OSError:
            raise Http404 from None
        response = FileResponse(avatar_file, content_type="image/webp")
        if etag:
            response["ETag"] = f'"{etag}"'
        return response

    def _group_for_its_admin(self, conversation_uuid):
        role = get_conversation_role(self.request.user, conversation_uuid)
        if role is None:
            raise Http404
        conversation = Conversation.objects.get(pk=conversation_uuid)
        if conversation.kind != Conversation.Kind.GROUP:
            raise Conflict(_("Avatars are only supported for group conversations."))
        if role != ConversationMember.Role.ADMIN:
            raise PermissionDenied(_("Only group admins can change the avatar."))
        return conversation

    @extend_schema(
        summary="Set a group's avatar",
        description=(
            "Group admins only. The square named by the crop fields is kept, "
            "as a WebP image."
        ),
        request={"multipart/form-data": AvatarUploadSerializer},
        responses={204: None},
    )
    def put(self, request, conversation_uuid):
        conversation = self._group_for_its_admin(conversation_uuid)
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        image = body.validated_data
        try:
            group_avatar_service.process_and_save_group_avatar(
                conversation,
                image["file"],
                image["crop_x"],
                image["crop_y"],
                image["crop_w"],
                image["crop_h"],
            )
        except ValueError, OSError:
            # Pillow raises OSError on bytes it cannot read or that stop
            # short, ValueError on a crop that leaves nothing.
            logger.warning(
                "Group avatar upload failed for conversation %s",
                conversation.uuid,
                exc_info=True,
            )
            raise ValidationError(
                {"file": [_("Invalid image or crop parameters.")]}
            ) from None
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        summary="Remove a group's avatar", request=None, responses={204: None}
    )
    def delete(self, request, conversation_uuid):
        group_avatar_service.delete_group_avatar(
            self._group_for_its_admin(conversation_uuid)
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
