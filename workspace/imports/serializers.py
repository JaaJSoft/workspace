from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from drf_spectacular.extensions import OpenApiSerializerFieldExtension
from drf_spectacular.plumbing import build_basic_type
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import ApiModelSerializer, InstantField, SummaryField

from .importers.base import importer_registry
from .models import ImportConnection, ImportJob, ImportJobItem, ImportLoginFlow
from .providers.registry import provider_registry
from .queries import user_connections_qs
from .services.jobs import progress_of, stats_of


class ProviderSummarySerializer(serializers.Serializer):
    slug = serializers.CharField()
    name = serializers.CharField()


class ProviderSerializer(ProviderSummarySerializer):
    auth = serializers.ChoiceField(
        choices=["credentials", "oauth2"],
        help_text="How a connection to it signs in.",
    )
    has_login_flow = serializers.BooleanField(
        source="login_flow",
        help_text=(
            "Whether it hands out the credentials itself, through a sign-in flow."
        ),
    )
    types = serializers.SerializerMethodField(
        help_text="The types of data it can supply."
    )

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_types(self, provider):
        return sorted(provider.kinds)


class ProviderField(serializers.Field):
    """The provider of a connection: its small object when read, its slug
    when written. A provider is an entry of the registry, not a row."""

    default_error_messages = {"unknown": gettext_lazy("Unknown provider.")}

    def to_representation(self, slug):
        provider = provider_registry.get(slug)
        return {"slug": slug, "name": provider.name if provider else slug}

    def to_internal_value(self, data):
        provider = provider_registry.get(data) if isinstance(data, str) else None
        if provider is None or not provider.is_available():
            self.fail("unknown")
        return provider.slug


class ProviderFieldSchema(OpenApiSerializerFieldExtension):
    target_class = ProviderField

    def map_serializer_field(self, auto_schema, direction):
        if direction == "response":
            return auto_schema.resolve_serializer(
                ProviderSummarySerializer, direction
            ).ref
        return build_basic_type(OpenApiTypes.STR)


class CapabilitiesSerializer(serializers.Serializer):
    """What the last check learned of the remote. Never authoritative."""

    types = serializers.ListField(
        child=serializers.CharField(),
        source="kinds",
        default=list,
        help_text="The types of data the remote supplies.",
    )
    quota_used = serializers.IntegerField(allow_null=True, default=None)
    quota_available = serializers.IntegerField(allow_null=True, default=None)
    server_version = serializers.CharField(allow_blank=True, default="")
    apps = serializers.ListField(child=serializers.CharField(), default=list)


class ConnectionSerializer(ApiModelSerializer):
    provider = ProviderField(help_text="Set when the connection is created.")
    secret = serializers.CharField(
        write_only=True,
        max_length=1000,
        trim_whitespace=False,
        help_text="The password or app token. Never read back.",
    )
    has_secret = serializers.SerializerMethodField()
    capabilities = CapabilitiesSerializer(read_only=True)

    class Meta:
        model = ImportConnection
        fields = [
            "uuid",
            "provider",
            "name",
            "base_url",
            "username",
            "secret",
            "has_secret",
            "capabilities",
            "last_checked_at",
            "last_error",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "uuid",
            "last_checked_at",
            "last_error",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "base_url": {"required": True, "allow_blank": False},
            "username": {"required": True, "allow_blank": False},
            "last_error": {
                "help_text": "Why the last check failed; empty when it went through."
            },
        }

    def get_has_secret(self, obj) -> bool:
        return bool(obj.secret_encrypted)

    def validate_provider(self, slug):
        if self.instance is not None:
            if slug != self.instance.provider:
                raise serializers.ValidationError(
                    _("A connection keeps its provider; create another connection.")
                )
            return slug
        if provider_registry.get(slug).auth != "credentials":
            raise serializers.ValidationError(
                _(
                    "This provider is connected through its sign-in flow, not a password."
                )
            )
        return slug


class ConnectionSummarySerializer(ApiModelSerializer):
    class Meta:
        model = ImportConnection
        fields = ["uuid", "name"]


class LoginFlowSerializer(ApiModelSerializer):
    provider = ProviderField()
    connection = ConnectionSerializer(
        read_only=True,
        allow_null=True,
        help_text="The connection the flow saved, once completed.",
    )

    class Meta:
        model = ImportLoginFlow
        fields = [
            "uuid",
            "provider",
            "name",
            "base_url",
            "login_url",
            "status",
            "error",
            "connection",
            "expires_at",
            "created_at",
        ]
        read_only_fields = [
            "uuid",
            "login_url",
            "status",
            "error",
            "expires_at",
            "created_at",
        ]
        extra_kwargs = {
            "name": {"help_text": "The name the connection will carry."},
            "login_url": {"help_text": "The page where the user approves Workspace."},
        }

    def validate_provider(self, slug):
        if not provider_registry.get(slug).login_flow:
            raise serializers.ValidationError(
                _("This provider has no sign-in flow: connect it with a password.")
            )
        return slug


class RemotePathField(serializers.CharField):
    """A path inside the remote tree, normalised to ``/a/b`` (``/`` for the
    root). Dot segments are refused: the HTTP client would collapse them and
    the request could leave the DAV root the connection was vetted for."""

    default_error_messages = {
        "dot_segments": gettext_lazy("The path must not contain '.' or '..' segments.")
    }

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_blank", True)
        kwargs.setdefault("default", "/")
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        segments = [s for s in value.split("/") if s]
        if any(s in (".", "..") for s in segments):
            self.fail("dot_segments")
        return "/" + "/".join(segments) if segments else "/"


class EntriesQuerySerializer(serializers.Serializer):
    path = RemotePathField(help_text="The remote folder to list; its root by default.")


class RemoteEntrySerializer(serializers.Serializer):
    """A file or a folder of the remote tree."""

    remote_id = serializers.CharField(
        source="id",
        help_text="What the import recognises it by: an id that survives a "
        "rename where the server gives one, else its path.",
    )
    path = serializers.CharField(
        help_text="Where it is; what `path` takes to list it, when it is a folder."
    )
    name = serializers.CharField()
    is_dir = serializers.BooleanField()
    size = serializers.IntegerField(allow_null=True)
    modified_at = InstantField(allow_null=True)
    etag = serializers.CharField(allow_blank=True)
    mime_type = serializers.CharField(allow_blank=True)


class AddressBookSerializer(serializers.Serializer):
    """An address book of the remote."""

    remote_id = serializers.CharField(
        source="id", help_text="What a job's contacts options name it by."
    )
    name = serializers.CharField()
    description = serializers.CharField(allow_blank=True)


class _PerTypeSerializer(serializers.Serializer):
    """One field per type of data the server imports, named after the type
    and read through the serializer its importer declares."""

    declared_as = None

    def get_fields(self):
        return {
            kind: getattr(importer_registry.get(kind), self.declared_as)(
                required=False, allow_null=True
            )
            for kind in importer_registry.kinds()
        }


class JobOptionsSerializer(_PerTypeSerializer):
    declared_as = "option_serializer"


class JobStatsSerializer(_PerTypeSerializer):
    declared_as = "stats_serializer"


def own_connections(queryset, context):
    return user_connections_qs(context["request"].user)


class JobSerializer(ApiModelSerializer):
    connection = SummaryField(
        ConnectionSummarySerializer,
        queryset=ImportConnection.objects.all(),
        narrow=own_connections,
    )
    types = serializers.ListField(
        source="kinds",
        child=serializers.CharField(max_length=30),
        allow_empty=False,
        help_text="The types of data to import, among the ones its provider supplies.",
    )
    options = JobOptionsSerializer(
        required=False,
        help_text=(
            "The settings of each type, read back as they were written. Null "
            "for a type the job does not import."
        ),
    )
    progress = serializers.SerializerMethodField(
        help_text=(
            "How far the job is, between 0 and 1. Null while it cannot be "
            "known: before it starts and while it lists what there is to import."
        )
    )
    stats = serializers.SerializerMethodField(
        help_text="The counters of each type. Null for a type not started yet."
    )

    class Meta:
        model = ImportJob
        fields = [
            "uuid",
            "status",
            "progress",
            "error",
            "connection",
            "types",
            "options",
            "stats",
            "cancel_requested_at",
            "created_at",
            "started_at",
            "finished_at",
        ]
        read_only_fields = [
            "uuid",
            "status",
            "error",
            "cancel_requested_at",
            "created_at",
            "started_at",
            "finished_at",
        ]
        # DRF derives a validator from the one-live-job-per-connection
        # constraint and would answer 400. A connection already at work is a
        # 409, which the constraint itself gives through the service.
        validators = []

    @extend_schema_field(
        serializers.FloatField(min_value=0, max_value=1, allow_null=True)
    )
    def get_progress(self, job):
        return progress_of(job)

    @extend_schema_field(JobStatsSerializer)
    def get_stats(self, job):
        return JobStatsSerializer(stats_of(job)).data

    def validate_options(self, options):
        return {kind: chosen for kind, chosen in options.items() if chosen is not None}


class JobItemSerializer(ApiModelSerializer):
    type = serializers.CharField(source="kind")
    remote_path = serializers.CharField(
        source="path", help_text="Where the entry was on the remote."
    )
    target = serializers.UUIDField(
        source="target_uuid",
        allow_null=True,
        help_text="The local object the entry became: a file, a contact.",
    )
    target_url = serializers.SerializerMethodField(
        help_text="Where the API serves that object; null without one."
    )

    class Meta:
        model = ImportJobItem
        fields = [
            "uuid",
            "type",
            "remote_id",
            "remote_path",
            "status",
            "target",
            "target_url",
            "error",
            "created_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_target_url(self, item):
        importer = importer_registry.get(item.kind)
        if item.target_uuid is None or importer is None:
            return None
        return importer.target_url(item.target_uuid)
