from django.contrib.auth import get_user_model
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.pagination import ListPagination
from workspace.core.serializers import (
    ActivityEventSerializer,
    ActivityEventsQuerySerializer,
    ActivitySourceSerializer,
    DailyCountSerializer,
    DailyCountsQuerySerializer,
    SourceStatsSerializer,
    WhoseActivitySerializer,
)
from workspace.core.services.activity import (
    MAX_ACTIVITY_OFFSET,
    EventFeed,
    TooDeep,
    Uncounted,
    get_daily_count_rows,
    get_source_stats,
    get_sources,
)


class ActivityEventPagination(ListPagination):
    # Every module builds offset + limit events in Python to merge them, so
    # a page costs its own length on top of its depth.
    max_limit = 100


@extend_schema(tags=["Activity"])
@extend_schema_view(
    get=extend_schema(
        summary="List what happened, newest first",
        description=(
            "The events of every module the caller can see, merged. The feed "
            "is paged but cannot be counted."
        ),
        parameters=[ActivityEventsQuerySerializer],
    )
)
class ActivityEventListView(ListAPIView):
    serializer_class = ActivityEventSerializer
    pagination_class = ActivityEventPagination
    filter_backends = []

    def list(self, request, *args, **kwargs):
        asked = ActivityEventsQuerySerializer(
            data=request.query_params, context=self.get_serializer_context()
        )
        asked.is_valid(raise_exception=True)
        user_id, viewer_id = asked.whose()
        feed = EventFeed(
            user_id=user_id,
            viewer_id=viewer_id,
            sources=asked.validated_data.get("source") or None,
            search=asked.validated_data.get("q") or None,
            visible_to=request.user,
        )
        try:
            events = self.paginate_queryset(feed)
        except Uncounted:
            raise ValidationError(
                {"count": [_("The activity feed cannot be counted.")]}
            ) from None
        except TooDeep:
            raise ValidationError(
                {
                    "offset": [
                        _("The feed is read %(depth)s events deep at most.")
                        % {"depth": MAX_ACTIVITY_OFFSET}
                    ]
                }
            ) from None
        actor_ids = {event["actor"]["id"] for event in events if event.get("actor")}
        context = {
            **self.get_serializer_context(),
            "sources": {source["slug"]: source for source in get_sources()},
            "actors": get_user_model().objects.in_bulk(actor_ids),
        }
        rows = ActivityEventSerializer(events, many=True, context=context).data
        return self.get_paginated_response(rows)


@extend_schema(tags=["Activity"])
class ActivitySourceListView(APIView):
    @extend_schema(
        summary="List the modules publishing activity",
        responses=ActivitySourceSerializer(many=True),
    )
    def get(self, request):
        return Response(
            ActivitySourceSerializer(get_sources(request.user), many=True).data
        )


@extend_schema(tags=["Activity"])
class ActivityDailyCountsView(APIView):
    @extend_schema(
        summary="Count the events of each day of a window",
        description="One row per day with activity, in date order.",
        parameters=[DailyCountsQuerySerializer],
        responses=DailyCountSerializer(many=True),
    )
    def get(self, request):
        asked = DailyCountsQuerySerializer(
            data=request.query_params, context={"request": request}
        )
        asked.is_valid(raise_exception=True)
        user_id, viewer_id = asked.whose()
        rows = get_daily_count_rows(
            user_id,
            asked.validated_data["start"],
            asked.validated_data["end"],
            viewer_id=viewer_id,
            visible_to=request.user,
        )
        return Response(DailyCountSerializer(rows, many=True).data)


@extend_schema(tags=["Activity"])
class ActivityStatsView(APIView):
    @extend_schema(
        summary="Read the numbers each module publishes about a user",
        description="One row per module with numbers to show, in module order.",
        parameters=[WhoseActivitySerializer],
        responses=SourceStatsSerializer(many=True),
    )
    def get(self, request):
        asked = WhoseActivitySerializer(
            data=request.query_params, context={"request": request}
        )
        asked.is_valid(raise_exception=True)
        user_id, viewer_id = asked.whose()
        rows = get_source_stats(user_id, viewer_id=viewer_id, visible_to=request.user)
        return Response(SourceStatsSerializer(rows, many=True).data)
