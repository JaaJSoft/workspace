from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import ApiModelSerializer, InstantField

from .models import APITokenLabel
from .services import presence as presence_service
from .services import presence_stream

PRESENCE_STATUSES = ["online", "away", "busy", "bot", "offline"]
MANUAL_STATUSES = sorted(presence_service.VALID_MANUAL_STATUSES)


class UserSummarySerializer(serializers.Serializer):
    """A user as every API answer shows one: an author, an assignee, a
    member, an actor. Enough to draw a name and an avatar without a second
    request - never a module's own variant of it."""

    id = serializers.IntegerField()
    username = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    avatar_url = serializers.SerializerMethodField()

    def get_avatar_url(self, user) -> str:
        return reverse("user-avatar-retrieve", args=[user.pk])


class UserSerializer(UserSummarySerializer):
    """A user read on their own: the summary and whether they are around."""

    status = serializers.SerializerMethodField(
        help_text="Whether they are around, as everyone sees it."
    )
    last_seen_at = serializers.SerializerMethodField(
        help_text="When they were last around; null when never."
    )

    def to_representation(self, user):
        # Read once: the status is worked out from the same sighting the
        # answer shows, so the two never disagree.
        user.last_seen = presence_service.get_last_seen(user.pk)
        return super().to_representation(user)

    @extend_schema_field(serializers.ChoiceField(choices=PRESENCE_STATUSES))
    def get_status(self, user):
        if user.pk in presence_stream.bot_user_ids():
            return "bot"
        return presence_service.status_from(
            presence_service.get_manual_status(user.pk), user.last_seen, timezone.now()
        )

    @extend_schema_field(InstantField(allow_null=True))
    def get_last_seen_at(self, user):
        seen = user.last_seen
        if not seen:
            return None
        # Shown to the half minute: an answer showing it stays the same between
        # two requests closer than that, so its ETag answers a 304. The status
        # is worked out from the exact sighting.
        shown = seen.replace(second=seen.second - seen.second % 30, microsecond=0)
        return InstantField().to_representation(shown)


class ProfileSerializer(UserSerializer):
    """The caller's own account: what everyone reads of it, and what is only
    theirs to know or to set."""

    email = serializers.EmailField(read_only=True)
    date_joined = InstantField(read_only=True)
    last_login = InstantField(read_only=True, allow_null=True)
    manual_status = serializers.ChoiceField(
        choices=MANUAL_STATUSES,
        help_text=(
            "The status the caller chose to show. `auto` follows their "
            "activity, `invisible` shows them offline."
        ),
    )

    def to_representation(self, user):
        user.manual_status = presence_service.get_manual_status(user.pk)
        return super().to_representation(user)


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(trim_whitespace=False, write_only=True)
    new_password = serializers.CharField(trim_whitespace=False, write_only=True)

    def validate_current_password(self, value):
        # Not `user.check_password()`: it saves a stored hash that needs an
        # upgrade, which signs the session out when the change is then
        # refused for another reason.
        if not check_password(value, self.context["request"].user.password):
            raise serializers.ValidationError(_("Current password is incorrect."))
        return value

    def validate_new_password(self, value):
        try:
            password_validation.validate_password(value, self.context["request"].user)
        except DjangoValidationError as error:
            raise serializers.ValidationError(list(error.messages)) from None
        return value


class PasswordRuleSerializer(serializers.Serializer):
    """One rule a new password has to follow."""

    code = serializers.ChoiceField(
        choices=["min_length", "numeric", "common", "similarity", "custom"]
    )
    text = serializers.CharField(help_text="The rule, in the caller's language.")
    value = serializers.IntegerField(
        allow_null=True, help_text="The number the rule sets, when it sets one."
    )


class PresenceWatchSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=presence_stream.MAX_IDS_PER_REQUEST,
        help_text="The users to read the status of, and to follow from now on.",
    )


# The status of each user asked about, keyed by id. A map has no field to
# declare, so its schema is written out; it lives here with the rest of the
# contract.
PRESENCE_MAP_SCHEMA = {
    "type": "object",
    "additionalProperties": {"type": "string", "enum": PRESENCE_STATUSES},
    "description": "The status of each user asked about, keyed by id.",
}


class GroupSummarySerializer(serializers.Serializer):
    """A group as every API answer shows one: the group of a project, of an
    address book, of a share."""

    id = serializers.IntegerField()
    name = serializers.CharField()


class MembershipSerializer(GroupSummarySerializer):
    """A group the caller is in."""

    has_folder = serializers.BooleanField(
        help_text="Whether the group has a shared folder in Files."
    )


class SettingSerializer(serializers.Serializer):
    module = serializers.CharField()
    key = serializers.CharField()
    value = serializers.JSONField(allow_null=True)


class SettingValueSerializer(serializers.Serializer):
    """The body of a single-setting write. A null or missing value removes it."""

    value = serializers.JSONField(allow_null=True, required=False, default=None)


# A module's settings as `{key: value}`. The keys and the type of each value
# are the module's own, declared in its `user_settings.py`.
MODULE_SETTINGS_SCHEMA = {
    "type": "object",
    "additionalProperties": {},
    "description": "Every setting stored in the module, keyed by its name.",
}


class APITokenSerializer(ApiModelSerializer):
    """An API token, named by the uuid of the label the app keeps for it:
    nothing of what the token is checked against leaves the server."""

    token_key = serializers.CharField(
        source="auth_token.token_key",
        read_only=True,
        help_text="The first characters of the token, to tell it from the others.",
    )
    created_at = InstantField(source="auth_token.created", read_only=True)
    expires_at = InstantField(
        source="auth_token.expiry",
        required=False,
        allow_null=True,
        default=None,
        help_text="When it stops working; null for a token that never expires.",
    )

    class Meta:
        model = APITokenLabel
        fields = ["uuid", "name", "token_key", "created_at", "expires_at"]
        read_only_fields = ["uuid"]

    def validate_expires_at(self, value):
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError(_("The expiry must be in the future."))
        return value


class APITokenCreatedSerializer(APITokenSerializer):
    token = serializers.CharField(
        read_only=True,
        help_text=(
            "The token itself, to send as `Authorization: Token <value>`. "
            "Answered once, when it is created."
        ),
    )

    class Meta(APITokenSerializer.Meta):
        fields = [*APITokenSerializer.Meta.fields, "token"]
