from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.generics import ListCreateAPIView, RetrieveAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict
from workspace.common.serializers import unreachable

from .filters import CallFilter
from .models import Call
from .queries import (
    acting_participants,
    own_participants,
    people_in,
    reachable_calls,
)
from .serializers import (
    CallSerializer,
    DiagnosticSignalSerializer,
    HeartbeatSerializer,
    IceServerSerializer,
    ParticipantSerializer,
    SaySerializer,
    SignalSerializer,
)
from .services import exchange, participants, presence
from .services.calls import call_of, with_people


@extend_schema(tags=["Calls"])
@extend_schema_view(
    get=extend_schema(
        summary="List the calls the caller may be in",
        description=(
            "Latest made first, with who is in each. `source` asks for the "
            "call of one conversation, which has none until someone asks for it."
        ),
    ),
    post=extend_schema(
        summary="Get the call of a conversation",
        description=(
            "Made the first time (201), the same one from then on (200). It "
            "stays empty until someone comes in."
        ),
        responses={200: CallSerializer, 201: CallSerializer},
    ),
)
class CallListView(ListCreateAPIView):
    queryset = Call.objects.none()
    serializer_class = CallSerializer
    filterset_class = CallFilter

    def get_queryset(self):
        return reachable_calls(self.request.user).order_by("-created_at", "-uuid")

    def paginate_queryset(self, queryset):
        return with_people(self.request.user, super().paginate_queryset(queryset))

    def create(self, request, *args, **kwargs):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        call, created = call_of(request.user, **body.validated_data)
        if call is None:
            raise unreachable("source")
        (call,) = with_people(request.user, [call])
        return Response(
            self.get_serializer(call).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


@extend_schema(tags=["Calls"])
@extend_schema_view(get=extend_schema(summary="Get a call and who is in it"))
class CallDetailView(RetrieveAPIView):
    queryset = Call.objects.none()
    serializer_class = CallSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return reachable_calls(self.request.user)

    def get_object(self):
        (call,) = with_people(self.request.user, [super().get_object()])
        return call


@extend_schema(tags=["Calls"])
class ParticipantListView(APIView):
    @extend_schema(
        summary="Come into a call",
        description=(
            "Someone is in a call once: coming in again takes them out of it on "
            "the page they were in. They stay for as long as their heartbeats "
            "come. Refused with 409 when the call is full."
        ),
        request=None,
        responses={201: ParticipantSerializer},
    )
    def post(self, request, call_uuid):
        call = get_object_or_404(reachable_calls(request.user), pk=call_uuid)
        try:
            participant = participants.enter(call, request.user)
        except participants.CallFull:
            raise Conflict(_("Call is full.")) from None
        participant.media_state = presence.FIRST_MEDIA_STATE
        return Response(
            ParticipantSerializer(participant).data, status=status.HTTP_201_CREATED
        )


@extend_schema(tags=["Calls"])
class ParticipantDetailView(APIView):
    @extend_schema(summary="Leave a call", request=None, responses={204: None})
    def delete(self, request, uuid):
        participants.leave(get_object_or_404(own_participants(request.user), pk=uuid))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ActingView(APIView):
    """What the caller does in a call, as the participant they are there."""

    serializer_class = None

    def act(self, participant, data):
        raise NotImplementedError

    def post(self, request, uuid):
        participant = get_object_or_404(
            acting_participants(request.user).select_related("call", "user"), pk=uuid
        )
        body = self.serializer_class(data=request.data)
        body.is_valid(raise_exception=True)
        self.act(participant, body.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Calls"])
@extend_schema_view(
    post=extend_schema(
        summary="Stay in a call, and say what one sends",
        description=(
            "Expected every few seconds. A 404 says the caller is no longer in "
            "the call."
        ),
        request=HeartbeatSerializer,
        responses={204: None},
    )
)
class HeartbeatView(ActingView):
    serializer_class = HeartbeatSerializer

    def act(self, participant, data):
        participants.report(participant, data["media_state"])


@extend_schema(tags=["Calls"])
@extend_schema_view(
    post=extend_schema(
        summary="Send a WebRTC signal to another participant of the call",
        request=SignalSerializer,
        responses={204: None},
    )
)
class SignalView(ActingView):
    serializer_class = SignalSerializer

    def act(self, participant, data):
        recipient = people_in(participant.call).filter(pk=data["recipient"]).first()
        if recipient is None:
            raise unreachable("recipient")
        exchange.send_signal(participant, recipient, data["signal"])


@extend_schema(tags=["Calls"])
@extend_schema_view(
    post=extend_schema(
        summary="Write in the chat of a call",
        description=(
            "Read by those who are in the call, in the `calls.message.sent` "
            "event. Nothing of it is kept."
        ),
        request=SaySerializer,
        responses={204: None},
    )
)
class SayView(ActingView):
    serializer_class = SaySerializer

    def act(self, participant, data):
        exchange.say(participant, data["text"])


@extend_schema(tags=["Calls"])
class IceServerListView(APIView):
    @extend_schema(
        summary="List the STUN and TURN servers a call connects through",
        responses=IceServerSerializer(many=True),
    )
    def get(self, request):
        servers = settings.CHAT_CALL_ICE_SERVERS
        return Response(IceServerSerializer(servers, many=True).data)


@extend_schema(tags=["Calls"])
class DiagnosticSignalView(APIView):
    @extend_schema(
        summary="Get a WebRTC signal of one's own back",
        description=(
            "For a connection test whose two ends are in one page: the signal "
            "comes back as a `calls.diagnostic_signal.sent` event."
        ),
        request=DiagnosticSignalSerializer,
        responses={204: None},
    )
    def post(self, request):
        body = DiagnosticSignalSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        exchange.echo_diagnostic_signal(request.user, body.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)
