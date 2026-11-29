from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.cache import cached_response
from workspace.common.mixins import CacheControlMixin
from workspace.core.serializers import SearchQuerySerializer, SearchResultSerializer
from workspace.core.services import search as search_service


@extend_schema(tags=["Search"])
class UnifiedSearchView(CacheControlMixin, APIView):
    @extend_schema(
        summary="Search every module at once",
        description=(
            "The best matches of each kind of thing the caller can open, "
            "kind after kind. Not paged: `limit` caps each kind."
        ),
        parameters=[SearchQuerySerializer],
        responses=SearchResultSerializer(many=True),
    )
    # The scope travels in the query string rather than being read from the
    # user's setting: the cache keys on the query parameters.
    @cached_response(120)
    def get(self, request):
        asked = SearchQuerySerializer(
            data=request.query_params, context={"request": request}
        )
        asked.is_valid(raise_exception=True)
        hits = search_service.search_modules(
            asked.validated_data["q"],
            request.user,
            asked.validated_data["limit"],
            scope=asked.validated_data["scope"],
            types=asked.validated_data.get("type") or None,
        )
        return Response(SearchResultSerializer(hits, many=True).data)
