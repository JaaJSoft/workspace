from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.mixins import CacheControlMixin

from ..queries import user_account_ids
from ..serializers import RecipientQuerySerializer, RecipientSerializer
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
            "first of the three that has it."
        ),
        parameters=[RecipientQuerySerializer],
        responses=RecipientSerializer(many=True),
    )
    def get(self, request):
        query = RecipientQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        history = Q(account_id__in=user_account_ids(request.user))
        if "account" in query.validated_data:
            history &= Q(account_id=query.validated_data["account"])
        found = recipient_suggestions(request.user, query.validated_data["q"], history)
        return Response(
            RecipientSerializer(found, many=True, context={"request": request}).data
        )
