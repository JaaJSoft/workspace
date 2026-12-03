import logging

from django.conf import settings as django_settings
from django.contrib.auth import password_validation, update_session_auth_hash
from django.contrib.auth.models import Group, User
from django.core.files.storage import default_storage
from django.db.models.functions import Lower
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveAPIView,
    RetrieveDestroyAPIView,
    RetrieveUpdateAPIView,
)
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import AvatarUploadSerializer
from workspace.core.events import emit
from workspace.core.sse_registry import notify_sse

from .events import PresenceChanged
from .filters import GroupFilter, SettingFilter, UserFilter
from .models import APITokenLabel, UserSetting
from .queries import (
    memberships,
    nameable_groups,
    pickable_users,
    readable_users,
    user_settings,
    user_tokens,
)
from .serializers import (
    MODULE_SETTINGS_SCHEMA,
    PRESENCE_MAP_SCHEMA,
    APITokenCreatedSerializer,
    APITokenSerializer,
    GroupSummarySerializer,
    MembershipSerializer,
    PasswordChangeSerializer,
    PasswordRuleSerializer,
    PresenceWatchSerializer,
    ProfileSerializer,
    SettingSerializer,
    SettingValueSerializer,
    UserSerializer,
    UserSummarySerializer,
)
from .services import api_tokens, presence_stream
from .services import avatar as avatar_service
from .services import presence as presence_service
from .services.oidc import is_oidc_managed
from .services.settings import delete_setting, get_module_settings, write_settings
from .settings_registry import UnknownModule, user_settings_registry

logger = logging.getLogger(__name__)


# ── Users ────────────────────────────────────────────────────


@extend_schema(tags=["Users"])
@extend_schema_view(
    get=extend_schema(
        summary="List the people of the workspace",
        description=(
            "Every active account a person can be picked from, by username. "
            "Assistants are left out. `q` narrows the list."
        ),
    )
)
class UserListView(CacheControlMixin, ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = User.objects.none()
    serializer_class = UserSummarySerializer
    filterset_class = UserFilter
    cache_max_age = 60

    def get_queryset(self):
        return pickable_users().order_by("username", "pk")


@extend_schema(tags=["Users"])
@extend_schema_view(
    get=extend_schema(
        summary="Get a user",
        description="An account that was deactivated answers like one that never existed.",
    )
)
class UserDetailView(RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    queryset = User.objects.none()
    serializer_class = UserSerializer
    lookup_url_kwarg = "user_id"

    def get_queryset(self):
        return readable_users()


@extend_schema(tags=["Users"])
@extend_schema_view(
    get=extend_schema(summary="Get the caller's own account"),
    patch=extend_schema(
        summary="Change the status the caller shows",
        description="`manual_status` is the one field of the account the API sets.",
    ),
)
class UserMeView(RetrieveUpdateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ProfileSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return self.request.user

    def perform_update(self, serializer):
        chosen = serializer.validated_data.get("manual_status")
        if chosen is not None:
            user = self.request.user
            presence_service.set_manual_status(user.pk, chosen)
            now = timezone.now()
            shown = presence_service.status_from(chosen, now, now)
            emit(PresenceChanged, {user.pk: shown}, actor=user)


@extend_schema(tags=["Users"])
class PasswordRulesView(APIView):
    permission_classes = [IsAuthenticated]

    _CODES = {
        "MinimumLengthValidator": "min_length",
        "NumericPasswordValidator": "numeric",
        "CommonPasswordValidator": "common",
        "UserAttributeSimilarityValidator": "similarity",
    }

    @extend_schema(
        summary="List the rules a new password has to follow",
        responses=PasswordRuleSerializer(many=True),
    )
    def get(self, request):
        validators = password_validation.get_password_validators(
            django_settings.AUTH_PASSWORD_VALIDATORS
        )
        rules = [
            {
                "code": self._CODES.get(type(validator).__name__, "custom"),
                "text": validator.get_help_text(),
                "value": getattr(validator, "min_length", None),
            }
            for validator in validators
        ]
        return Response(PasswordRuleSerializer(rules, many=True).data)


@extend_schema(tags=["Users"])
class PasswordView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PasswordChangeSerializer

    @extend_schema(
        summary="Change the caller's password",
        description=(
            "Takes the current password and the new one, checked against the "
            "password rules. The session stays open. Refused with 403 for an "
            "account whose password an identity provider manages."
        ),
        responses={204: None},
    )
    @sensitive_variables()
    def put(self, request):
        if is_oidc_managed(request.user):
            raise PermissionDenied(
                _(
                    "Your password is managed by your identity provider "
                    "and cannot be changed here."
                )
            )
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        request.user.set_password(body.validated_data["new_password"])
        request.user.save(update_fields=["password"])
        update_session_auth_hash(request, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Users"])
class UserAvatarRetrieveView(CacheControlMixin, APIView):
    """Serve a user's avatar image (public).

    Cache 5 min hot, then 24 h of stale-while-revalidate: the browser
    paints the cached copy instantly and quietly re-fetches in the
    background. The ETag below makes the revalidation a cheap 304.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    cache_max_age = 300
    cache_stale_while_revalidate = 86400

    @extend_schema(
        summary="Get user avatar",
        description="Serve the avatar image for a given user. A bot without one gets the default bot picture; anyone else gets 404.",
        responses={
            (200, "image/webp"): OpenApiTypes.BINARY,
            (200, "image/svg+xml"): OpenApiTypes.BINARY,
            304: OpenApiResponse(description="Not modified"),
            404: OpenApiResponse(description="No avatar found"),
        },
    )
    def get(self, request, user_id):
        user = readable_users().filter(pk=user_id).values("bot_profile").first()
        if user is None:
            return HttpResponse(status=404)
        path = avatar_service.get_avatar_path(user_id)
        if not default_storage.exists(path):
            if user["bot_profile"] is None:
                return HttpResponse(status=404)
            return self._default_bot_avatar()

        etag = avatar_service.get_avatar_etag(user_id)
        if etag:
            if_none_match = request.META.get("HTTP_IF_NONE_MATCH")
            if if_none_match and if_none_match.strip('"') == etag:
                response = HttpResponse(status=304)
                response["ETag"] = f'"{etag}"'
                return response

        avatar_file = default_storage.open(path, "rb")
        response = FileResponse(avatar_file, content_type="image/webp")
        if etag:
            response["ETag"] = f'"{etag}"'
        return response

    def _default_bot_avatar(self):
        # ConditionalGetMiddleware derives the ETag from the body and answers 304.
        return HttpResponse(
            avatar_service.BOT_AVATAR_PATH.read_bytes(), content_type="image/svg+xml"
        )


@extend_schema(tags=["Users"])
class UserAvatarView(GenericAPIView):
    """The caller's own picture. Everyone reads it at ``/users/{user_id}/avatar``."""

    permission_classes = [IsAuthenticated]
    serializer_class = AvatarUploadSerializer
    parser_classes = [MultiPartParser]

    @extend_schema(
        summary="Set the caller's avatar",
        description="The square named by the crop fields is kept, as a WebP image.",
        request={"multipart/form-data": AvatarUploadSerializer},
        responses={204: None},
    )
    def put(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        image = body.validated_data
        try:
            avatar_service.process_and_save_avatar(
                request.user,
                image["file"],
                image["crop_x"],
                image["crop_y"],
                image["crop_w"],
                image["crop_h"],
            )
        except ValueError, OSError:
            # Pillow raises OSError on bytes it cannot read or that stop
            # short, ValueError on a crop that leaves nothing.
            logger.warning(
                "Avatar upload failed for user %s", request.user.id, exc_info=True
            )
            raise ValidationError(
                {"file": [_("Invalid image or crop parameters.")]}
            ) from None
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        summary="Remove the caller's avatar", request=None, responses={204: None}
    )
    def delete(self, request):
        avatar_service.delete_avatar(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Users"])
class UserPresenceView(GenericAPIView):
    """Presence of the users a page displays, followed live by the SSE stream."""

    permission_classes = [IsAuthenticated]
    serializer_class = PresenceWatchSerializer

    @extend_schema(
        summary="Read the status of users, and follow them",
        description=(
            "Answers the status of each listed user, keyed by id, and adds "
            "them to the users the caller's SSE streams follow: later "
            "changes arrive as `users.presence.changed` events."
        ),
        responses={200: PRESENCE_MAP_SCHEMA},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        ids = body.validated_data["ids"]
        if presence_stream.watch(request.user.pk, ids):
            notify_sse("presence", request.user.pk)
        return Response(presence_stream.as_payload(presence_stream.statuses_of(ids)))


# ── Groups ───────────────────────────────────────────────────


@extend_schema(tags=["Users"])
@extend_schema_view(
    get=extend_schema(
        summary="List the groups the caller may name",
        description=(
            "For a picker that addresses a team the caller may not belong to, "
            "such as sharing a file with a group. A hidden group is listed "
            "to its members only."
        ),
    )
)
class GroupListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = Group.objects.none()
    serializer_class = GroupSummarySerializer
    filterset_class = GroupFilter
    # The groups of an instance, listed whole.
    pagination_class = None

    def get_queryset(self):
        return nameable_groups(self.request.user).order_by(Lower("name"), "pk")


@extend_schema(tags=["Users"])
@extend_schema_view(get=extend_schema(summary="List the groups the caller is in"))
class MembershipListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = Group.objects.none()
    serializer_class = MembershipSerializer
    pagination_class = None

    def get_queryset(self):
        return memberships(self.request.user)


# ── Settings ─────────────────────────────────────────────────


def _setting_not_found():
    # Also what a setting no module declares answers, and one only the server
    # writes: the API has nothing to write there.
    return NotFound(_("Setting not found."))


@extend_schema(tags=["Settings"])
@extend_schema_view(get=extend_schema(summary="List the caller's settings"))
class SettingsListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = UserSetting.objects.none()
    serializer_class = SettingSerializer
    filterset_class = SettingFilter
    # What one person stored: a few dozen rows at most.
    pagination_class = None

    def get_queryset(self):
        return user_settings(self.request.user).order_by("module", "key")


@extend_schema(tags=["Settings"])
class SettingDetailView(APIView):
    """Read, write or delete a single setting identified by module + key."""

    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Get a setting", responses=SettingSerializer)
    def get(self, request, module, key):
        # Read through the cached module dict (invalidated by set/delete)
        # instead of querying the row: the context processors already warm
        # this cache on every page load.
        settings_map = get_module_settings(request.user, module)
        if key not in settings_map:
            raise _setting_not_found()
        setting = {"module": module, "key": key, "value": settings_map[key]}
        return Response(SettingSerializer(setting).data)

    @extend_schema(
        summary="Create or update a setting",
        description=(
            "The value is checked against the setting its module declares, and "
            "the response carries what was stored. A null value removes the "
            "setting."
        ),
        request=SettingValueSerializer,
        responses=SettingSerializer,
    )
    def put(self, request, module, key):
        body = SettingValueSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        if not user_settings_registry.is_writable(module, key):
            raise _setting_not_found()
        try:
            stored = write_settings(
                request.user, module, {key: body.validated_data["value"]}
            )
        except serializers.ValidationError as error:
            raise serializers.ValidationError({"value": error.detail[key]}) from None
        setting = {"module": module, "key": key, "value": stored[key]}
        return Response(SettingSerializer(setting).data)

    @extend_schema(summary="Delete a setting", responses={204: None})
    def delete(self, request, module, key):
        if not user_settings_registry.is_writable(module, key) or not delete_setting(
            request.user, module, key
        ):
            raise _setting_not_found()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Settings"])
class SettingsModuleView(APIView):
    """Bulk read or write every setting within a single module.

    Lets clients hydrate or update several related settings in one round-trip
    instead of N separate single-key requests. On SQLite the batch is one
    transaction, so the writer-lock is acquired once for all of it, which
    dramatically reduces the contention window that causes ``database is
    locked`` errors when users change several settings in quick succession.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Get all settings in a module",
        # The read of one setting, a segment deeper, is generated the same id.
        operation_id="api_v1_settings_module_retrieve",
        responses={200: MODULE_SETTINGS_SCHEMA},
    )
    def get(self, request, module):
        return Response(get_module_settings(request.user, module))

    @extend_schema(
        summary="Create or update several settings of a module",
        description=(
            "A JSON object of `{key: value}` pairs, each checked against the "
            "setting the module declares; a null value removes its key. "
            "Nothing is written when one value is refused. Answers the full "
            "state of the module after the update."
        ),
        request={"application/json": MODULE_SETTINGS_SCHEMA},
        responses={200: MODULE_SETTINGS_SCHEMA},
    )
    def patch(self, request, module):
        data = request.data
        if not isinstance(data, dict):
            raise ValidationError(
                {"detail": _("Body must be a JSON object of {key: value} pairs.")}
            )
        try:
            write_settings(request.user, module, data)
        except UnknownModule:
            raise _setting_not_found() from None
        return Response(get_module_settings(request.user, module))


# ── API tokens ───────────────────────────────────────────────


class TokenRowsMixin:
    """The caller's own tokens that still work."""

    permission_classes = [IsAuthenticated]
    queryset = APITokenLabel.objects.none()
    serializer_class = APITokenSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_tokens(self.request.user)


@extend_schema(tags=["Auth"])
@extend_schema_view(
    get=extend_schema(summary="List API tokens"),
    post=extend_schema(
        summary="Create an API token",
        description=(
            "The token itself is answered once, here, and can never be read "
            "again. Send it as `Authorization: Token <value>`."
        ),
        responses={201: APITokenCreatedSerializer},
    ),
)
class APITokenListView(TokenRowsMixin, ListCreateAPIView):
    # A person's tokens, listed whole.
    pagination_class = None

    def create(self, request, *args, **kwargs):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        fields = body.validated_data
        label, token = api_tokens.create_token(
            request.user,
            name=fields.get("name", ""),
            expires_at=fields["auth_token"]["expiry"],
        )
        label.token = token
        return Response(
            APITokenCreatedSerializer(
                label, context=self.get_serializer_context()
            ).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"])
@extend_schema_view(
    get=extend_schema(summary="Get an API token"),
    delete=extend_schema(summary="Revoke an API token"),
)
class APITokenDetailView(TokenRowsMixin, RetrieveDestroyAPIView):
    def perform_destroy(self, instance):
        api_tokens.revoke_token(instance)
