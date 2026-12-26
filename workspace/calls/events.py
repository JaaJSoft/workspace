"""The events the calls module announces.

What becomes of a call is told to everyone who may be in it. What is said in
it is told to those who are, on their own streams: nobody keeps it.
"""

from rest_framework import serializers

from workspace.common.serializers import InstantField
from workspace.core.events import ActorField, Event
from workspace.users.serializers import UserSummarySerializer

from .queries import people_in
from .sources import call_source_registry

# How long a WebRTC signal is worth handing over: past it, the negotiation it
# belongs to has been given up or started again.
_SIGNAL_LIFETIME = 30


def _audience(call):
    return call_source_registry.get(call.source_type).audience(call.source_uuid)


class _AboutACall(Event):
    uuid = serializers.UUIDField()
    # What the call belongs to: ``{"type": "conversation", "uuid": "..."}``.
    source = serializers.SerializerMethodField()

    def get_source(self, call) -> dict:
        return {"type": call.source_type, "uuid": str(call.source_uuid)}

    @staticmethod
    def recipients(call, context):
        return _audience(call)


class CallStarted(_AboutACall):
    type = "calls.call.started"

    started_by = ActorField()


class CallEnded(_AboutACall):
    type = "calls.call.ended"

    # In seconds.
    duration = serializers.SerializerMethodField()

    def get_duration(self, call) -> int:
        return self.context["duration"]


class _AboutAParticipant(Event):
    uuid = serializers.UUIDField()
    call = serializers.UUIDField(source="call_id")
    user = UserSummarySerializer()

    @staticmethod
    def recipients(participant, context):
        return _audience(participant.call)


class _WithMediaState(_AboutAParticipant):
    media_state = serializers.SerializerMethodField()

    def get_media_state(self, participant) -> dict:
        return self.context["media_state"]


class ParticipantJoined(_WithMediaState):
    type = "calls.participant.joined"

    joined_at = InstantField()


class ParticipantUpdated(_WithMediaState):
    """They mute themselves, or start to share their screen."""

    type = "calls.participant.updated"


class ParticipantLeft(_AboutAParticipant):
    type = "calls.participant.left"


class SignalSent(Event):
    """A WebRTC signal from one participant to another, whose user is named by
    ``to`` in ``emit()``."""

    type = "calls.signal.sent"
    ephemeral = True
    lifetime = _SIGNAL_LIFETIME

    participant = serializers.UUIDField()
    recipient = serializers.UUIDField()
    signal = serializers.JSONField()


class MessageSent(Event):
    """What a participant wrote in the call. It is read by those who are there,
    and has no resource to read back."""

    type = "calls.message.sent"
    ephemeral = True

    call = serializers.UUIDField(source="call_id")
    participant = serializers.UUIDField(source="uuid")
    sender = UserSummarySerializer(source="user")
    text = serializers.SerializerMethodField()

    def get_text(self, participant) -> str:
        return self.context["text"]

    @staticmethod
    def recipients(participant, context):
        return people_in(participant.call).values_list("user_id", flat=True)


class DiagnosticSignalSent(Event):
    """A signal of the connection diagnostic, echoed to whoever sent it."""

    type = "calls.diagnostic_signal.sent"
    ephemeral = True
    lifetime = _SIGNAL_LIFETIME

    lane = serializers.CharField()
    signal = serializers.JSONField()
    run_id = serializers.CharField()
