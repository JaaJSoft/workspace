from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Prefetch
from django.urls import reverse
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.ai.models import AgentGoal, ScheduledMessage
from workspace.ai.services.reasoning import ReasoningEffort
from workspace.common.serializers import (
    ApiModelSerializer,
    InstantField,
    MultilineField,
    unreachable,
)
from workspace.projects.serializers import TaskReferencesHtmlField
from workspace.users.serializers import GroupSummarySerializer, UserSummarySerializer

from .models import (
    Conversation,
    ConversationMember,
    Message,
    MessageAttachment,
    MessageInteraction,
    PinnedMessage,
    Reaction,
)
from .services.avatar import conversation_avatar_initial
from .services.bot_tasks import can_manage_bot_task
from .services.call_signaling import DIAGNOSTIC_LANES
from .services.conversations import members_allow_clear
from .services.sending import MAX_FILES

User = get_user_model()

# An answer keyed by conversation uuid: no serializer can name its keys.
UNREAD_COUNTS_SCHEMA = {
    "type": "object",
    "properties": {
        "total": {
            "type": "integer",
            "description": (
                "The unread messages of every conversation but those whose "
                "notification level is `none`."
            ),
        },
        "conversations": {
            "type": "object",
            "additionalProperties": {"type": "integer"},
            "description": "The unread count of each conversation holding one, by uuid.",
        },
    },
    "required": ["total", "conversations"],
}


class ConversationMemberSerializer(ApiModelSerializer):
    user = UserSummarySerializer(read_only=True)
    notification_level = serializers.SerializerMethodField(
        help_text="The caller's own setting: null on anyone else's membership."
    )

    class Meta:
        model = ConversationMember
        fields = ["user", "role", "joined_at", "last_read_at", "notification_level"]
        read_only_fields = fields

    @extend_schema_field(
        serializers.ChoiceField(
            choices=ConversationMember.NotificationLevel.choices, allow_null=True
        )
    )
    def get_notification_level(self, member):
        own = member.user_id == self.context["request"].user.id
        return member.notification_level if own else None


class MemberAddSerializer(serializers.Serializer):
    user = serializers.IntegerField(help_text="The id of the user to bring in.")

    def validate_user(self, user_id):
        user = (
            User.objects.filter(pk=user_id, is_active=True)
            .select_related("bot_profile")
            .first()
        )
        if user is None:
            raise unreachable()
        return user


class MemberUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(
        choices=ConversationMember.Role.choices,
        required=False,
        help_text="Group admins only.",
    )
    notification_level = serializers.ChoiceField(
        choices=ConversationMember.NotificationLevel.choices,
        required=False,
        help_text="On the caller's own membership only.",
    )


class ConversationSummarySerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=Conversation.Kind.choices)
    title = serializers.CharField()


class LastMessageSerializer(ApiModelSerializer):
    author = UserSummarySerializer()
    has_attachments = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ["uuid", "author", "body", "created_at", "has_attachments"]

    def get_has_attachments(self, message) -> bool:
        return bool(message.attachments.all())


class ConversationSerializer(ApiModelSerializer):
    """A conversation as its reader sees it. The rows come from
    ``services.conversation_rows``, which loads what is read here."""

    created_by = UserSummarySerializer(allow_null=True)
    avatar_url = serializers.SerializerMethodField(
        help_text="The group's picture; null for a conversation without one."
    )
    avatar_initial = serializers.SerializerMethodField()
    members = ConversationMemberSerializer(many=True)
    groups = GroupSummarySerializer(many=True)
    member_count = serializers.SerializerMethodField()
    last_message = LastMessageSerializer(allow_null=True)
    unread_count = serializers.IntegerField()
    is_pinned = serializers.BooleanField()
    pin_position = serializers.IntegerField(allow_null=True)
    is_bot_conversation = serializers.SerializerMethodField()
    can_clear = serializers.SerializerMethodField()
    my_role = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            "uuid",
            "kind",
            "title",
            "description",
            "created_by",
            "created_at",
            "updated_at",
            "has_avatar",
            "avatar_url",
            "avatar_initial",
            "members",
            "groups",
            "member_count",
            "last_message",
            "unread_count",
            "is_pinned",
            "pin_position",
            "is_bot_conversation",
            "can_clear",
            "my_role",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_avatar_url(self, conversation):
        if not conversation.has_avatar:
            return None
        return reverse("chat-conversation-avatar", args=[conversation.pk])

    def get_avatar_initial(self, conversation) -> str:
        return conversation_avatar_initial(conversation, self.context["request"].user)

    def get_member_count(self, conversation) -> int:
        return len(conversation.members.all())

    def get_is_bot_conversation(self, conversation) -> bool:
        return any(
            hasattr(member.user, "bot_profile") for member in conversation.members.all()
        )

    def get_can_clear(self, conversation) -> bool:
        return members_allow_clear(
            self.context["request"].user, list(conversation.members.all())
        )

    @extend_schema_field(
        serializers.ChoiceField(choices=ConversationMember.Role.choices)
    )
    def get_my_role(self, conversation):
        reader = self.context["request"].user.id
        return next(
            (m.role for m in conversation.members.all() if m.user_id == reader), None
        )


class ConversationCreateSerializer(serializers.Serializer):
    members = serializers.ListField(
        child=serializers.IntegerField(),
        min_length=1,
        required=False,
        help_text=(
            "The ids of the other people: one for a direct message, several "
            "for a group."
        ),
    )
    groups = serializers.ListField(
        child=serializers.IntegerField(),
        min_length=1,
        required=False,
        help_text="The ids of the groups whose members the conversation follows.",
    )
    title = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )

    def validate(self, attrs):
        members, groups = attrs.get("members"), attrs.get("groups")
        if members and groups:
            raise serializers.ValidationError(
                {"members": gettext("Name either members or groups, not both.")}
            )
        if not members and not groups:
            raise serializers.ValidationError(
                {"members": gettext("Name the members of the conversation, or groups.")}
            )
        return attrs


class ConversationUpdateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(required=False, allow_blank=True)


class ReactionSerializer(ApiModelSerializer):
    user = UserSummarySerializer()

    class Meta:
        model = Reaction
        fields = ["uuid", "emoji", "user", "created_at"]


class AttachmentSerializer(ApiModelSerializer):
    is_image = serializers.BooleanField()
    is_video = serializers.BooleanField()
    is_audio = serializers.BooleanField()
    content_url = serializers.SerializerMethodField(
        help_text="The bytes, to show in place."
    )
    download_url = serializers.SerializerMethodField(
        help_text="The bytes, as a file to save."
    )
    message = serializers.UUIDField(source="message_id")
    author = UserSummarySerializer(source="message.author")

    class Meta:
        model = MessageAttachment
        fields = [
            "uuid",
            "original_name",
            "mime_type",
            "type",
            "size",
            "is_image",
            "is_video",
            "is_audio",
            "duration_seconds",
            "content_url",
            "download_url",
            "created_at",
            "message",
            "author",
        ]

    def get_content_url(self, attachment) -> str:
        return reverse("chat-attachment-content", args=[attachment.pk])

    def get_download_url(self, attachment) -> str:
        return reverse("chat-attachment-download", args=[attachment.pk])


class ReplyToSerializer(ApiModelSerializer):
    author = UserSummarySerializer()
    body = serializers.SerializerMethodField(
        help_text="The first 200 characters of the message replied to."
    )

    class Meta:
        model = Message
        fields = ["uuid", "author", "body", "deleted_at"]

    def get_body(self, message) -> str:
        body = message.body or ""
        return body[:200] + "…" if len(body) > 200 else body


class LinkPreviewSerializer(serializers.Serializer):
    url = serializers.URLField(source="preview.url")
    title = serializers.CharField(source="preview.title")
    description = serializers.CharField(source="preview.description")
    image_url = serializers.URLField(source="preview.image_url", allow_blank=True)
    favicon_url = serializers.URLField(source="preview.favicon_url", allow_blank=True)
    site_name = serializers.CharField(source="preview.site_name")


class MessageInteractionSerializer(ApiModelSerializer):
    interacted_by = UserSummarySerializer(allow_null=True)

    class Meta:
        model = MessageInteraction
        fields = [
            "uuid",
            "kind",
            "payload",
            "state",
            "interacted_at",
            "interacted_by",
        ]


class MessageSerializer(ApiModelSerializer):
    """A message. Its rows come through ``with_message_relations``."""

    conversation = ConversationSummarySerializer()
    author = UserSummarySerializer()
    reactions = ReactionSerializer(many=True)
    attachments = AttachmentSerializer(many=True)
    link_previews = LinkPreviewSerializer(many=True)
    reply_to = ReplyToSerializer(allow_null=True)
    thread_root = serializers.UUIDField(
        source="thread_root_id",
        allow_null=True,
        help_text="The uuid of the message the thread hangs from; null outside one.",
    )
    interaction = MessageInteractionSerializer(allow_null=True)
    pinned_at = serializers.SerializerMethodField(
        help_text="When the message was pinned; null for one that is not."
    )
    pinned_by = serializers.SerializerMethodField()
    # Stored once for every member; the links depend on who reads.
    body_html = TaskReferencesHtmlField(
        render=lambda message, context: message.body_html,
        text_of=lambda message: message.body,
    )

    class Meta:
        model = Message
        fields = [
            "uuid",
            "kind",
            "tool_data",
            "conversation",
            "author",
            "body",
            "body_html",
            "edited_at",
            "created_at",
            "deleted_at",
            "reactions",
            "attachments",
            "link_previews",
            "reply_to",
            "thread_root",
            "reply_count",
            "last_reply_at",
            "interaction",
            "pinned_at",
            "pinned_by",
        ]
        read_only_fields = fields

    def _pin(self, message):
        return next(iter(message.pinned_in.all()), None)

    @extend_schema_field(InstantField(allow_null=True))
    def get_pinned_at(self, message):
        pin = self._pin(message)
        return None if pin is None else InstantField().to_representation(pin.created_at)

    @extend_schema_field(UserSummarySerializer(allow_null=True))
    def get_pinned_by(self, message):
        pin = self._pin(message)
        return None if pin is None else UserSummarySerializer(pin.pinned_by).data


def with_message_relations(messages):
    """*messages* with every related row ``MessageSerializer`` reads, loaded up front."""
    return messages.select_related(
        "conversation",
        "author",
        "author__bot_profile",
        "reply_to",
        "reply_to__author",
        "interaction",
        "interaction__interacted_by",
    ).prefetch_related(
        Prefetch("reactions", queryset=Reaction.objects.select_related("user")),
        "attachments",
        "link_previews__preview",
        Prefetch(
            "pinned_in", queryset=PinnedMessage.objects.select_related("pinned_by")
        ),
    )


class AsksAssistantSerializer(serializers.Serializer):
    """What a request that has the assistant answer may say of the answer."""

    reasoning_effort = serializers.ChoiceField(
        choices=ReasoningEffort.choices,
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "How long the assistant thinks before it answers. Left to its "
            "model without it, or when the model does not take that level."
        ),
    )


class MessageCreateSerializer(AsksAssistantSerializer):
    body = MultilineField(
        required=False,
        default="",
        allow_blank=True,
        trim_whitespace=True,
        max_length=settings.CHAT_MESSAGE_MAX_LENGTH,
    )
    reply_to = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The message answered; the new one joins its thread.",
    )
    files = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=MAX_FILES,
        help_text="Files of the caller's to attach, by uuid.",
    )
    duration = serializers.FloatField(
        required=False,
        allow_null=True,
        default=None,
        help_text="Seconds of the one uploaded recording, for a voice message.",
    )


class MessageEditSerializer(serializers.Serializer):
    body = MultilineField(max_length=settings.CHAT_MESSAGE_MAX_LENGTH)


class ReaderSerializer(serializers.Serializer):
    """A member a message was sent to, and when they read it."""

    user = UserSummarySerializer()
    read_at = InstantField(allow_null=True, help_text="Null while it is unread.")


class MemberMessageCountSerializer(serializers.Serializer):
    user = UserSummarySerializer()
    count = serializers.IntegerField()


class ConversationStatsSerializer(serializers.Serializer):
    message_count = serializers.IntegerField()
    reaction_count = serializers.IntegerField()
    first_message_at = InstantField(allow_null=True)
    last_message_at = InstantField(allow_null=True)
    messages_per_member = MemberMessageCountSerializer(many=True)


class InteractionAnswerSerializer(AsksAssistantSerializer):
    option_index = serializers.IntegerField(min_value=0)


class SaveToFilesSerializer(serializers.Serializer):
    folder = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The folder to save into; the root of the caller's files without it.",
    )


class _BotTaskSerializer(ApiModelSerializer):
    """What a goal and a scheduled message share: the assistant carrying it
    out, who set it, and whether the caller may change it."""

    bot = UserSummarySerializer(read_only=True)
    created_by = UserSummarySerializer(read_only=True)
    can_manage = serializers.SerializerMethodField()

    def get_can_manage(self, task) -> bool:
        return can_manage_bot_task(self.context["request"].user, task)


class AgentGoalSerializer(_BotTaskSerializer):
    class Meta:
        model = AgentGoal
        fields = [
            "uuid",
            "title",
            "goal",
            "success_criteria",
            "constraints",
            "reporting",
            "notes",
            "outcome",
            "status",
            "deadline",
            "next_check_at",
            "last_checked_at",
            "check_count",
            "bot",
            "created_by",
            "can_manage",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "uuid",
            "outcome",
            "last_checked_at",
            "check_count",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "title": {"required": False, "allow_blank": True},
            "next_check_at": {"required": False, "allow_null": True},
        }

    def validate_goal(self, value):
        if not value.strip():
            raise serializers.ValidationError(
                serializers.CharField.default_error_messages["blank"]
            )
        return value.strip()

    def validate_status(self, value):
        # Users can pause/resume a goal from the UI; closing one goes through
        # the DELETE endpoint (abandoned) or the bot's complete_agent_goal.
        if value not in (AgentGoal.Status.ACTIVE, AgentGoal.Status.PAUSED):
            raise serializers.ValidationError(
                gettext("Status can only be set to 'active' or 'paused'.")
            )
        return value

    def validate_next_check_at(self, value):
        # Same floor the agent's own update_agent_goal tool obeys: rescheduling
        # a check-in from the UI must not fire a full LLM run right away.
        return None if value is None else AgentGoal.clamp_next_check(value)


class ScheduledMessageSerializer(_BotTaskSerializer):
    class Meta:
        model = ScheduledMessage
        fields = [
            "uuid",
            "prompt",
            "kind",
            "scheduled_at",
            "recurrence_unit",
            "recurrence_interval",
            "recurrence_time",
            "recurrence_day",
            "next_run_at",
            "last_run_at",
            "is_active",
            "bot",
            "created_by",
            "can_manage",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "uuid",
            "next_run_at",
            "last_run_at",
            "is_active",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        # ONCE schedules derive next_run_at from scheduled_at, which is non-null
        # in the model. Resolve the effective (kind, scheduled_at) pair against
        # the existing instance for partial updates so we can't half-mutate a
        # recurring row into ONCE without supplying a fire time.
        kind = attrs.get("kind", getattr(self.instance, "kind", None))
        if kind == ScheduledMessage.Kind.ONCE:
            if "scheduled_at" in attrs:
                scheduled_at = attrs["scheduled_at"]
            else:
                scheduled_at = getattr(self.instance, "scheduled_at", None)
            if scheduled_at is None:
                raise serializers.ValidationError(
                    {
                        "scheduled_at": gettext(
                            'scheduled_at is required when kind is "once".'
                        ),
                    }
                )
        return attrs


class CallMediaStateSerializer(serializers.Serializer):
    """What a participant sends. One they said nothing of is left out."""

    audio = serializers.BooleanField(required=False)
    video = serializers.BooleanField(required=False)
    screen = serializers.BooleanField(required=False)


class CallParticipantSerializer(serializers.Serializer):
    user = UserSummarySerializer()
    media_state = CallMediaStateSerializer(
        help_text="What the participant last said they send."
    )


class CallSerializer(serializers.Serializer):
    """The call of a conversation. Without one, ``is_active`` is false and
    every other key is null or empty."""

    is_active = serializers.BooleanField()
    uuid = serializers.UUIDField(allow_null=True)
    started_by = UserSummarySerializer(allow_null=True)
    started_at = InstantField(allow_null=True)
    media_kind = serializers.CharField(allow_null=True)
    participants = CallParticipantSerializer(many=True)


class CallJoinSerializer(serializers.Serializer):
    call = CallSerializer()
    ice_servers = serializers.ListField(
        child=serializers.DictField(), help_text="What a WebRTC connection is given."
    )


class CallSignalSerializer(serializers.Serializer):
    recipient = serializers.IntegerField(help_text="The id of the member to signal.")
    signal = serializers.DictField()


class CallHeartbeatSerializer(serializers.Serializer):
    media_state = CallMediaStateSerializer(
        required=False, default=None, allow_null=True
    )


class CallDiagnosticSignalSerializer(serializers.Serializer):
    lane = serializers.ChoiceField(choices=sorted(DIAGNOSTIC_LANES))
    signal = serializers.DictField()
    run_id = serializers.CharField()
