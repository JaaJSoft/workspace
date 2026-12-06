"""The conversions the optimize operation may apply to a file."""

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from ..serializers import ConversionSerializer
from ..services.conversions import CONVERSIONS


@extend_schema(tags=["Files"])
class ConversionListView(APIView):
    @extend_schema(
        summary="List the conversions that optimize files",
        description=(
            "What an 'optimize' operation does to each kind of file it takes. "
            "A file no conversion takes is not offered the action."
        ),
        responses=ConversionSerializer(many=True),
    )
    def get(self, request):
        return Response(ConversionSerializer(CONVERSIONS, many=True).data)
