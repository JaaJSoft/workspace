from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListAPIView, RetrieveUpdateDestroyAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.ai.models import ScheduledMessage
from workspace.users.services.settings import get_user_timezone

from ..serializers import ScheduledMessageSerializer
from ..services.bot_tasks import can_manage_bot_task
from ..services.conversations import user_conversation_ids
from .context import ConversationMixin

TIMING_FIELDS = {
    "scheduled_at",
    "recurrence_unit",
    "recurrence_interval",
    "recurrence_time",
    "recurrence_day",
    "kind",
}


def _active_schedules():
    return ScheduledMessage.objects.filter(is_active=True).select_related(
        "bot", "created_by"
    )


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(
        summary="List the messages an assistant is to send later",
        description="The active ones, the next to run first.",
    )
)
class ScheduledMessageListView(ConversationMixin, ListAPIView):
    queryset = ScheduledMessage.objects.none()
    serializer_class = ScheduledMessageSerializer
    pagination_class = None

    def get_queryset(self):
        return (
            _active_schedules()
            .filter(conversation_id=self.conversation_uuid)
            .order_by("next_run_at", "uuid")
        )


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(summary="Get a scheduled message"),
    patch=extend_schema(
        summary="Change a scheduled message",
        description="The person who scheduled it only.",
    ),
    delete=extend_schema(
        summary="Cancel a scheduled message",
        description="The person who scheduled it only.",
    ),
)
class ScheduledMessageDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = ScheduledMessage.objects.none()
    serializer_class = ScheduledMessageSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _active_schedules().filter(
            conversation_id__in=user_conversation_ids(self.request.user)
        )

    def _own_schedule(self):
        schedule = self.get_object()
        if not can_manage_bot_task(self.request.user, schedule):
            raise PermissionDenied(
                _("Only the person who scheduled this message can change it.")
            )
        return schedule

    def update(self, request, *args, **kwargs):
        schedule = self._own_schedule()
        body = self.get_serializer(schedule, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        changes = dict(body.validated_data)
        for field, value in changes.items():
            setattr(schedule, field, value)
        # A one-time message cannot go through compute_next_run(): it
        # deactivates one, taking the call for the dispatcher's after a run.
        if TIMING_FIELDS & changes.keys():
            if schedule.kind == ScheduledMessage.Kind.ONCE:
                schedule.next_run_at = schedule.scheduled_at
            else:
                schedule.compute_next_run(user_tz=get_user_timezone(request.user))
            changes["next_run_at"] = schedule.next_run_at
        # Only the columns this request changed, and only while the schedule
        # is still active: the dispatcher writes next_run_at and is_active
        # while the request runs, and a one-time message that fired meanwhile
        # must not come back to fire twice.
        updated = ScheduledMessage.objects.filter(
            pk=schedule.pk, is_active=True
        ).update(**changes, updated_at=timezone.now())
        if not updated:
            raise Http404
        return Response(self.get_serializer(self.get_object()).data)

    def destroy(self, request, *args, **kwargs):
        schedule = self._own_schedule()
        schedule.is_active = False
        schedule.save(update_fields=["is_active"])
        return Response(status=status.HTTP_204_NO_CONTENT)
