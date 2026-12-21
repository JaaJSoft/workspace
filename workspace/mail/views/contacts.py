from drf_spectacular.utils import extend_schema
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.mixins import CacheControlMixin

from ..filters import CorrespondentFilter
from ..models import MailCorrespondent
from ..queries import user_correspondents
from ..serializers import (
    MailCorrespondentSerializer,
    RecipientQuerySerializer,
    RecipientSerializer,
)
from ..services.recipients import recipient_suggestions


@extend_schema(tags=["Mail - Messages"])
class RecipientListView(CacheControlMixin, APIView):
    # Short: a contact added from the dropdown must show up on the next search.
    cache_max_age = 60
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Suggest people to write to",
        description=(
            "The persons of the address book, every email of each, then the "
            "workspace accounts, then the correspondents of past messages, "
            "the most frequent first. An address appears once, under the "
            "first of the three that has it. Correspondents are recounted in "
            "the background, so a new one can take a minute to be suggested."
        ),
        parameters=[RecipientQuerySerializer],
        responses=RecipientSerializer(many=True),
    )
    def get(self, request):
        query = RecipientQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        correspondents = user_correspondents(request.user)
        if "account" in query.validated_data:
            correspondents = correspondents.filter(
                account_id=query.validated_data["account"]
            )
        found = recipient_suggestions(
            request.user, query.validated_data["q"], correspondents
        )
        return Response(
            RecipientSerializer(found, many=True, context={"request": request}).data
        )


@extend_schema(
    tags=["Mail - Messages"],
    summary="List the addresses the caller's accounts exchanged messages with",
    description=(
        "One row per account and address, the most messages first. Recounted "
        "in the background shortly after a sync brings messages in or takes "
        "them away, so a message just received can take a minute to count."
    ),
)
class MailCorrespondentListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = MailCorrespondent.objects.none()
    serializer_class = MailCorrespondentSerializer
    filterset_class = CorrespondentFilter

    def get_queryset(self):
        return (
            user_correspondents(self.request.user)
            .select_related("account")
            .order_by("-message_count", "email", "uuid")
        )
