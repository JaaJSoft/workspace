"""Rotating and cropping an image, and editing one with a prompt.

A rotation and a crop are stored next to the file and shown in its place:
its bytes are never rewritten. An AI edit answers a picture and stores
nothing, for the caller to keep or to refine.
"""

import logging

from django.conf import settings
from django.http import HttpResponse
from django.utils.translation import gettext as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import BadGateway, Unavailable

from ..actions import ActionRegistry
from ..models import File
from ..queries import FilePermission
from ..serializers import (
    AIEditSerializer,
    FileContentStale,
    FileLocked,
    ImageEditResultSerializer,
    ImageEditSerializer,
    ImageRotateSerializer,
    locked_payload,
)
from ..services.image_edits import rotate_edit, save_image_edit
from ..services.locking import LockConflict, StaleContent
from ..services.thumbnails.versions import thumbnail_version
from .context import NodeMixin, refuse_quarantined

logger = logging.getLogger(__name__)

_REFUSALS = {
    412: OpenApiResponse(description="The file's content changed meanwhile."),
    423: OpenApiResponse(description="Someone else holds the lock."),
}


class _ImageEditView(NodeMixin, APIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not ActionRegistry.is_action_available(
            "edit_image", request.user, self.node, permission=self.permission
        ):
            raise PermissionDenied(_("This file cannot be rotated or cropped."))

    def _store(self, edit):
        file_obj = self.node
        try:
            save_image_edit(file_obj, edit, acting_user=self.request.user)
        except LockConflict as conflict:
            raise FileLocked(locked_payload(conflict.holder)) from conflict
        except StaleContent:
            raise FileContentStale() from None
        # The redraw may already be done: it runs in-process where Celery is
        # eager, and a worker can be quick. Otherwise the client waits for
        # the files.processing.settled event.
        row = (
            File.objects.filter(pk=file_obj.pk)
            .values_list("has_thumbnail", "thumbnail_revision")
            .first()
        )
        if row is None:
            # Deleted for good since the edit was saved.
            raise NotFound()
        drawn, revision = row
        return Response(
            ImageEditResultSerializer(
                {
                    "image_edit": file_obj.image_edit,
                    "version": thumbnail_version(revision),
                    "thumbnail_ready": bool(drawn),
                }
            ).data
        )


@extend_schema(tags=["Files"])
class ImageEditView(_ImageEditView):
    @extend_schema(
        summary="Rotate and crop an image",
        description=(
            "The rotation, clockwise after the EXIF orientation, and the "
            "crop, in fractions of the rotated image, shown in place of the "
            "image."
        ),
        request=ImageEditSerializer,
        responses={200: ImageEditResultSerializer, **_REFUSALS},
    )
    def put(self, request, uuid):
        body = ImageEditSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return self._store(body.validated_data["edit"])

    @extend_schema(
        summary="Show an image as it was stored",
        description="Drops its rotation and its crop.",
        responses={200: ImageEditResultSerializer, **_REFUSALS},
    )
    def delete(self, request, uuid):
        return self._store(None)


@extend_schema(tags=["Files"])
class ImageRotateView(_ImageEditView):
    @extend_schema(
        summary="Rotate an image a quarter turn",
        description=(
            "Turns what the image shows now, crop included: clockwise (1) "
            "or anticlockwise (-1)."
        ),
        request=ImageRotateSerializer,
        responses={200: ImageEditResultSerializer, **_REFUSALS},
    )
    def post(self, request, uuid):
        body = ImageRotateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        turns = body.validated_data["quarter_turns"]
        return self._store(rotate_edit(self.node.image_edit, turns))


@extend_schema(tags=["Files"])
class AIEditView(NodeMixin, APIView):
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    # It spends the instance's AI budget: not for someone a file is shared with.
    needs = {"POST": FilePermission.EDIT}

    @extend_schema(
        summary="Edit an image with a prompt",
        description=(
            "Answers the edited picture and stores nothing. `file` takes the "
            "result of a previous edit, to refine it, in place of the stored "
            "image. 503 on a server without an image model."
        ),
        request={"multipart/form-data": AIEditSerializer},
        responses={(200, "image/png"): OpenApiTypes.BINARY},
    )
    def post(self, request, uuid):
        from workspace.ai.services.image import MAX_EDIT_SOURCE_BYTES, ai_edit_image

        if not settings.AI_IMAGE_MODEL:
            raise Unavailable(_("No image model is configured."))
        file_obj = self.node
        # The stored bytes are sent to the AI provider: a read like any other.
        refuse_quarantined(file_obj)
        if file_obj.node_type != File.NodeType.FILE or file_obj.category != "image":
            raise ValidationError({"detail": _("Only an image can be edited.")})
        body = AIEditSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data

        if "file" in data:
            source = data["file"].read()
        elif (file_obj.size or 0) > MAX_EDIT_SOURCE_BYTES:
            raise ValidationError({"detail": _("This image is too large to edit.")})
        else:
            try:
                with file_obj.content.open("rb") as handle:
                    source = handle.read()
            except OSError, ValueError:
                raise NotFound(_("This file has no content.")) from None
        try:
            image = ai_edit_image(source, data["prompt"], data["size"])
        except ValueError:
            raise ValidationError(
                {"prompt": [_("The image model refused this request.")]}
            ) from None
        except RuntimeError:
            logger.exception("AI image edit failed")
            raise BadGateway(_("Image editing failed.")) from None
        return HttpResponse(image, content_type="image/png")
