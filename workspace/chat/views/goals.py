from django.db import transaction
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListCreateAPIView, RetrieveUpdateDestroyAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.ai.models import AgentGoal
from workspace.ai.services.agent_goals import close_goal, update_open_goal
from workspace.common.exceptions import Conflict

from ..serializers import AgentGoalSerializer
from ..services.bot_tasks import can_manage_bot_task
from ..services.conversations import (
    conversation_bot,
    lock_conversation,
    user_conversation_ids,
)
from ..services.temporary import keep_conversation
from .context import ConversationMixin, wrong_kind

OPEN = (AgentGoal.Status.ACTIVE, AgentGoal.Status.PAUSED)


def _open_goals():
    return AgentGoal.objects.filter(status__in=OPEN).select_related("bot", "created_by")


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(
        summary="List the goals the assistant of a conversation works on",
        description="The open ones, the next to be checked first.",
    ),
    post=extend_schema(
        summary="Give the assistant of a conversation a goal",
        description=(
            "It checks in on it by itself, from `next_check_at` on: five "
            "minutes from now at the earliest, which is also the default."
        ),
    ),
)
class AgentGoalListView(ConversationMixin, ListCreateAPIView):
    queryset = AgentGoal.objects.none()
    serializer_class = AgentGoalSerializer
    pagination_class = None

    def get_queryset(self):
        return (
            _open_goals()
            .filter(conversation_id=self.conversation_uuid)
            .order_by("next_check_at", "uuid")
        )

    def create(self, request, *args, **kwargs):
        bot = conversation_bot(self.conversation_uuid)
        if bot is None:
            raise wrong_kind(_("This conversation has no AI bot."))
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        goal_status = data.get("status", AgentGoal.Status.ACTIVE)
        first_check = data.get("next_check_at") or (
            timezone.now() + AgentGoal.MIN_CHECK_INTERVAL
        )
        with transaction.atomic():
            # Two creates would each count the same goals and both pass the cap.
            lock_conversation(self.conversation_uuid)
            active = AgentGoal.objects.filter(
                conversation_id=self.conversation_uuid,
                bot=bot,
                status=AgentGoal.Status.ACTIVE,
            ).count()
            if (
                goal_status == AgentGoal.Status.ACTIVE
                and active >= AgentGoal.MAX_ACTIVE_PER_CONVERSATION
            ):
                raise Conflict(_("Too many active goals in this conversation."))
            goal = AgentGoal.objects.create(
                conversation_id=self.conversation_uuid,
                bot=bot,
                created_by=request.user,
                title=((data.get("title") or "").strip() or data["goal"])[:200],
                goal=data["goal"],
                success_criteria=(data.get("success_criteria") or "").strip(),
                constraints=(data.get("constraints") or "").strip(),
                reporting=(data.get("reporting") or "").strip(),
                notes=(data.get("notes") or "").strip(),
                status=goal_status,
                deadline=data.get("deadline"),
                next_check_at=AgentGoal.clamp_next_check(first_check),
            )
            keep_conversation(self.conversation_uuid, by=request.user)
        return Response(self.get_serializer(goal).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(summary="Get a goal"),
    patch=extend_schema(
        summary="Change a goal, pause it or resume it",
        description="The person who set it only.",
    ),
    delete=extend_schema(
        summary="Stop a goal", description="The person who set it only."
    ),
)
class AgentGoalDetailView(RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated]
    queryset = AgentGoal.objects.none()
    serializer_class = AgentGoalSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _open_goals().filter(
            conversation_id__in=user_conversation_ids(self.request.user)
        )

    def _own_goal(self):
        goal = self.get_object()
        if not can_manage_bot_task(self.request.user, goal):
            raise PermissionDenied(
                _("Only the person who set this goal can change it.")
            )
        return goal

    def update(self, request, *args, **kwargs):
        goal = self._own_goal()
        body = self.get_serializer(goal, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        # Only the fields the request changed, and only while the goal is open:
        # the agent may have closed it, and the check-in worker moved
        # next_check_at, since the row was loaded.
        if not update_open_goal(goal, body.validated_data):
            raise Http404
        return Response(self.get_serializer(self.get_object()).data)

    def destroy(self, request, *args, **kwargs):
        goal = self._own_goal()
        outcome = goal.outcome or "Stopped by the user."
        if not close_goal(goal, AgentGoal.Status.ABANDONED, outcome):
            raise Http404
        return Response(status=status.HTTP_204_NO_CONTENT)
