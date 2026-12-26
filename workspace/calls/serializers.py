from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import ApiModelSerializer, InstantField
from workspace.users.serializers import UserSummarySerializer

from .models import Call, Participant

# Of what is written in the chat of a call.
MESSAGE_MAX_LENGTH = 2000

# The two ends of a connection diagnostic, by where a signal is headed.
DIAGNOSTIC_LANES = ("to_callee", "to_caller")


class MediaStateSerializer(serializers.Serializer):
    """What a participant sends. A key left out of a request reads as false."""

    audio = serializers.BooleanField(default=False)
    video = serializers.BooleanField(default=False)
    screen = serializers.BooleanField(default=False)


class ParticipantSerializer(ApiModelSerializer):
    user = UserSummarySerializer(read_only=True)
    media_state = MediaStateSerializer(read_only=True)

    class Meta:
        model = Participant
        fields = ["uuid", "user", "media_state", "joined_at"]
        read_only_fields = fields


class CallSourceSerializer(serializers.Serializer):
    """What a call belongs to, a row of another module."""

    type = serializers.CharField(
        source="source_type", help_text="The kind of row: `conversation`."
    )
    uuid = serializers.UUIDField(source="source_uuid")
    name = serializers.CharField(source="source_name", read_only=True)
    url = serializers.CharField(source="source_url", read_only=True)


class CallSerializer(ApiModelSerializer):
    source = CallSourceSerializer(source="*")
    live_since = serializers.SerializerMethodField(
        help_text="When the first of those who are in it came in, null while it is empty."
    )
    participants = ParticipantSerializer(source="people", many=True, read_only=True)

    class Meta:
        model = Call
        fields = ["uuid", "source", "live_since", "participants"]

    @extend_schema_field(InstantField(allow_null=True))
    def get_live_since(self, call):
        # A call whose people all stopped answering is over, a little before
        # the sweep says so.
        return (
            InstantField().to_representation(call.live_since) if call.people else None
        )


class HeartbeatSerializer(serializers.Serializer):
    media_state = MediaStateSerializer()


class SignalSerializer(serializers.Serializer):
    recipient = serializers.UUIDField(
        help_text="The participant it is for, in the same call."
    )
    signal = serializers.DictField()


class SaySerializer(serializers.Serializer):
    text = serializers.CharField(max_length=MESSAGE_MAX_LENGTH)


class IceServerSerializer(serializers.Serializer):
    """A STUN or TURN server, as ``RTCPeerConnection`` takes it."""

    urls = serializers.CharField()
    username = serializers.CharField(default="")
    credential = serializers.CharField(default="")


class DiagnosticSignalSerializer(serializers.Serializer):
    lane = serializers.ChoiceField(choices=DIAGNOSTIC_LANES)
    signal = serializers.DictField()
    run_id = serializers.CharField(max_length=64)
