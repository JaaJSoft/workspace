"""The people found by their body: their crops, and the answers to who they are."""

from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Gone
from workspace.common.mixins import CacheControlMixin
from workspace.common.views import BatchView

from ..models import Appearance
from ..queries import user_appearances
from ..serializers import (
    AppearanceBatchResultSerializer,
    AppearancePersonSerializer,
    AppearanceSerializer,
    UndoSerializer,
)
from ..services import appearance_review
from ..services.undo_tokens import UndoExpired
from .faces import FacesMixin, contact, stored_webp_response


def _appearances(user):
    return (
        user_appearances(user)
        .select_related("person", "suggested_person")
        .order_by("file_id", "box_x", "uuid")
    )


@extend_schema(tags=["Photos - Faces"])
class AppearanceCropView(FacesMixin, CacheControlMixin, APIView):
    """The WebP of the torso of a person found by their body.

    Never changes (a new analysis makes new rows), so the browser may keep
    it; private, as it is somebody's picture.
    """

    cache_max_age = 7 * 24 * 3600

    @extend_schema(
        summary="Get the crop of a person found by their body",
        responses={200: OpenApiResponse(description="A WebP image.")},
    )
    def get(self, request, uuid):
        crop = (
            user_appearances(request.user)
            .filter(pk=uuid)
            .values_list("crop", flat=True)
            .first()
        )
        return stored_webp_response(crop)


@extend_schema(tags=["Photos - Faces"])
class AppearanceBatchView(FacesMixin, BatchView):
    """One answer for several people found by their body.

    confirm: they are the person their clothes suggest; reject: they are not
    the person named - the one suggested, the one they were said to be, or
    the one the review asked about (both skip whoever is suggested or said to
    be someone else by now); hide: nobody to name; assign: they are this
    contact.

    A review, so it is not all or nothing: each one that cannot take the
    answer is skipped with a reason. A confirm or an assign naming someone
    another person of the photo already is goes through when their boxes
    overlap - the same person boxed twice, hidden as nobody new to ask about -
    and is skipped as `already_in_photo` otherwise, still rejecting the
    suggested person, or the one named without a suggestion, and hiding them,
    so they are not asked about again. One unknown uuid still refuses the
    whole request.
    """

    queryset = Appearance.objects.none()
    serializer_class = AppearanceSerializer
    batch_name = "Appearance"
    batch_answer = AppearanceBatchResultSerializer
    batch_actions = {
        appearance_review.CONFIRM: AppearancePersonSerializer,
        appearance_review.REJECT: AppearancePersonSerializer,
        appearance_review.ASSIGN: AppearancePersonSerializer,
        appearance_review.HIDE: None,
    }

    def get_queryset(self):
        return user_appearances(self.request.user)

    def _apply(self, action, rows, data):
        user = self.request.user
        person = None
        if "person" in data:
            person = contact(user, data["person"], within="data")
        result = appearance_review.apply(user, action, rows, person=person)
        changed = _appearances(user).in_bulk(result.done)
        return {
            "changed": [changed[pk] for pk in result.done if pk in changed],
            "skipped": [
                {"uuid": pk, "reason": reason} for pk, reason in result.skipped
            ],
            "undo_token": result.undo,
        }

    def perform_confirm(self, rows, data):
        return self._apply(appearance_review.CONFIRM, rows, data)

    def perform_reject(self, rows, data):
        return self._apply(appearance_review.REJECT, rows, data)

    def perform_assign(self, rows, data):
        return self._apply(appearance_review.ASSIGN, rows, data)

    def perform_hide(self, rows, data):
        return self._apply(appearance_review.HIDE, rows, data)


@extend_schema(tags=["Photos - Faces"])
class AppearanceUndoView(FacesMixin, APIView):
    @extend_schema(
        summary="Undo an answer for several people found by their body",
        description=(
            "Answers those put back. 410 once the few minutes of the token have passed."
        ),
        request=UndoSerializer,
        responses={200: AppearanceSerializer(many=True)},
    )
    def post(self, request):
        body = UndoSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            restored = appearance_review.undo(
                request.user, body.validated_data["token"]
            )
        except UndoExpired:
            raise Gone(_("Too late to undo.")) from None
        rows = _appearances(request.user).filter(pk__in=restored)
        return Response(AppearanceSerializer(rows, many=True).data)
