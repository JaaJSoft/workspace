from django.conf import settings
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict

from ..serializers import (
    CallDiagnosticSignalSerializer,
    CallHeartbeatSerializer,
    CallJoinSerializer,
    CallSerializer,
    CallSignalSerializer,
    unknown,
)
from ..services import calls
from ..services.call_signaling import send_diagnostic_signal, send_signal
from ..services.conversations import is_active_member, is_bot_conversation
from .context import ConversationMixin


@extend_schema(tags=["Chat - Calls"])
class CallStateView(ConversationMixin, APIView):
    @extend_schema(
        summary="Get the call of a conversation",
        description="Without a call, `is_active` is false and the rest empty.",
        responses=CallSerializer,
    )
    def get(self, request, conversation_uuid):
        session = calls.get_active_call(conversation_uuid)
        return Response(CallSerializer(calls.call_state(session)).data)


@extend_schema(tags=["Chat - Calls"])
class CallJoinView(ConversationMixin, APIView):
    @extend_schema(
        summary="Join the call of a conversation, starting it if there is none",
        request=None,
        responses=CallJoinSerializer,
    )
    def post(self, request, conversation_uuid):
        if is_bot_conversation(conversation_uuid):
            raise Conflict(_("Calls are not available in AI conversations."))
        try:
            session, _started, _joined = calls.start_or_join_call(
                request.user, conversation_uuid
            )
        except calls.CallFull:
            raise Conflict(_("Call is full.")) from None
        joined = {
            "call": calls.call_state(session),
            "ice_servers": getattr(settings, "CHAT_CALL_ICE_SERVERS", []),
        }
        return Response(CallJoinSerializer(joined).data)


@extend_schema(tags=["Chat - Calls"])
class CallLeaveView(APIView):
    # No membership gate: someone who just left the conversation must still be
    # able to drop out of its call. Leaving a call one is not in does nothing.
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Leave the call of a conversation", request=None, responses={204: None}
    )
    def post(self, request, conversation_uuid):
        calls.leave_call(request.user, conversation_uuid)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Calls"])
class CallSignalView(ConversationMixin, APIView):
    @extend_schema(
        summary="Relay a WebRTC signal to another member of the call",
        request=CallSignalSerializer,
        responses={204: None},
    )
    def post(self, request, conversation_uuid):
        body = CallSignalSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        recipient = body.validated_data["recipient"]
        if not is_active_member(recipient, conversation_uuid):
            raise ValidationError({"recipient": [unknown(recipient).detail[0]]})
        # A signal belongs to a call: its envelope carries the session, which
        # the page filters on. Without a call there is nothing to signal.
        session = calls.get_active_call(conversation_uuid)
        if session is None:
            raise Conflict(_("No active call."))
        send_signal(
            session.uuid, recipient, request.user.id, body.validated_data["signal"]
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Calls"])
class CallHeartbeatView(ConversationMixin, APIView):
    @extend_schema(
        summary="Stay in the call, and say what one sends",
        request=CallHeartbeatSerializer,
        responses={204: None},
    )
    def post(self, request, conversation_uuid):
        body = CallHeartbeatSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        session = calls.get_active_call(conversation_uuid)
        if session is None:
            raise Conflict(_("No active call."))
        media_state = body.validated_data["media_state"] or dict(
            calls.DEFAULT_MEDIA_STATE
        )
        if calls.touch_presence(session.uuid, request.user.id, media_state):
            calls._broadcast(
                conversation_uuid,
                "call_participant_updated",
                {
                    "session_id": str(session.uuid),
                    "user_id": request.user.id,
                    "media_state": media_state,
                },
                exclude_user_id=request.user.id,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Calls"])
class CallDiagnosticSignalView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Echo a diagnostic WebRTC signal back to its sender",
        request=CallDiagnosticSignalSerializer,
        responses={204: None},
    )
    def post(self, request):
        body = CallDiagnosticSignalSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        signal = body.validated_data
        send_diagnostic_signal(
            request.user.id, signal["lane"], signal["signal"], signal["run_id"]
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
