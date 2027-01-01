"""What the endpoints spanning modules answer, and what their query strings take."""

from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import CallerOrIdField, InstantField, ValuesField
from workspace.users.serializers import UserSummarySerializer

from .events import event_registry, matches
from .module_registry import SearchScope, registry
from .services import search as search_service
from .services.activity import allowed_activity_sources


def _unknown_choices(values, known):
    """Refuse the first of *values* outside *known*, in ChoiceField's words:
    one the caller cannot see reads like one that does not exist."""
    for value in values:
        if value not in known:
            message = serializers.ChoiceField.default_error_messages["invalid_choice"]
            raise serializers.ValidationError(message.format(input=value))


class StreamQuerySerializer(serializers.Serializer):
    type = ValuesField(
        child=serializers.CharField(),
        required=False,
        help_text=(
            "The events to receive: a type (`chat.message.created`), or every "
            "type under a prefix (`chat.*`, `chat.message.*`). Every type by "
            "default."
        ),
    )
    cursor = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text=(
            "The `id` of the last event received, to be sent what was queued "
            "since. The `Last-Event-ID` header says the same, and wins. An id "
            "the stream cannot use starts it from now."
        ),
    )
    # Text, not a number: whatever is not the caller's id is refused alike.
    user = serializers.CharField(
        required=False,
        help_text=(
            "For a page: the id of the user it was rendered for. The stream "
            "is refused when someone else is signed in by now."
        ),
    )

    def validate_type(self, patterns):
        declared = event_registry.types()
        for pattern in patterns:
            if not any(matches(pattern, event_type) for event_type in declared):
                message = serializers.ChoiceField.default_error_messages[
                    "invalid_choice"
                ]
                raise serializers.ValidationError(message.format(input=pattern))
        return patterns


class ModuleSummarySerializer(serializers.Serializer):
    """A module as every answer naming one shows it."""

    slug = serializers.CharField()
    name = serializers.CharField()
    icon = serializers.CharField()
    color = serializers.CharField()


class ModuleSerializer(ModuleSummarySerializer):
    description = serializers.CharField()
    url = serializers.CharField(
        allow_null=True, help_text="The module's page; null for one without a page."
    )
    order = serializers.IntegerField()
    is_active = serializers.BooleanField(source="active")
    is_preview = serializers.BooleanField(source="preview")
    is_on_dashboard = serializers.BooleanField(source="show_on_dashboard")


@extend_schema_field(ModuleSummarySerializer)
class _ModuleField(serializers.Field):
    """The module a row names by its slug, as its summary."""

    def __init__(self, **kwargs):
        super().__init__(source="module_slug", read_only=True, **kwargs)

    def to_representation(self, slug):
        return ModuleSummarySerializer(registry.get(slug)).data


class ActivitySourceSerializer(serializers.Serializer):
    """A module publishing events in the activity feed."""

    slug = serializers.CharField()
    label = serializers.CharField()
    icon = serializers.CharField()
    color = serializers.CharField()


class ActivityEventSerializer(serializers.Serializer):
    """Something that happened in a module. The context carries ``sources``
    (by slug) and ``actors`` (users by id), read once for the page."""

    icon = serializers.CharField()
    label = serializers.CharField()
    description = serializers.CharField()
    url = serializers.CharField()
    meta_icon = serializers.CharField(
        allow_null=True, help_text="The icon of `meta_text`."
    )
    meta_text = serializers.CharField(
        allow_null=True,
        help_text="A second line where the module has one: a date, a project.",
    )
    created_at = InstantField(source="timestamp")
    source = serializers.SerializerMethodField()
    actor = serializers.SerializerMethodField(
        help_text="Who did it; null for what nobody in particular did."
    )

    @extend_schema_field(ActivitySourceSerializer)
    def get_source(self, event):
        return self.context["sources"][event["source"]]

    @extend_schema_field(UserSummarySerializer(allow_null=True))
    def get_actor(self, event):
        user = self.context["actors"].get((event.get("actor") or {}).get("id"))
        return None if user is None else UserSummarySerializer(user).data


class DailyCountSerializer(serializers.Serializer):
    date = serializers.DateField()
    count = serializers.IntegerField()


class SourceStatsSerializer(serializers.Serializer):
    source = ActivitySourceSerializer()
    counts = serializers.DictField(
        child=serializers.IntegerField(),
        help_text="The numbers this source publishes, by name.",
    )


class WhoseActivitySerializer(serializers.Serializer):
    user = CallerOrIdField(
        required=False,
        help_text=(
            "Whose activity: a user id, or `me`. The caller's own by default. "
            "Someone else's is what the caller is allowed to see of it."
        ),
    )

    def whose(self):
        """``(user_id, viewer_id)``: the caller's own activity has no viewer."""
        caller = self.context["request"].user.pk
        asked = self.validated_data.get("user", caller)
        return asked, (None if asked == caller else caller)


class ActivityEventsQuerySerializer(WhoseActivitySerializer):
    source = ValuesField(
        child=serializers.CharField(),
        required=False,
        help_text="The sources to keep, by slug; every source by default.",
    )
    q = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text=(
            "Text the label, the description, or the actor's username or full "
            "name holds."
        ),
    )

    def validate_source(self, slugs):
        _unknown_choices(slugs, allowed_activity_sources(self.context["request"].user))
        return slugs


class DailyCountsQuerySerializer(WhoseActivitySerializer):
    start = serializers.DateField(help_text="First day of the window.")
    end = serializers.DateField(help_text="Last day of the window, included.")

    def validate(self, attrs):
        if attrs["end"] < attrs["start"]:
            raise serializers.ValidationError(
                {"end": _("The window ends before it starts.")}
            )
        return attrs


class SearchTagSerializer(serializers.Serializer):
    label = serializers.CharField()
    color = serializers.CharField()


class SearchResultSerializer(serializers.Serializer):
    uuid = serializers.CharField()
    type = serializers.CharField(
        source="provider_slug",
        help_text="The kind of thing found, the value the `type` filter takes.",
    )
    name = serializers.CharField()
    url = serializers.CharField()
    icon = serializers.CharField(source="type_icon")
    matched_value = serializers.CharField(help_text="The text the query was found in.")
    match_type = serializers.CharField(
        help_text="Where it was found: the name, the content..."
    )
    date = serializers.CharField(
        allow_null=True, help_text="A date to show next to the result, as text."
    )
    tags = SearchTagSerializer(many=True)
    module = _ModuleField()


class SearchQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        min_length=search_service.MIN_QUERY_LENGTH, help_text="The text to find."
    )
    scope = serializers.ChoiceField(
        choices=SearchScope.CHOICES,
        required=False,
        default=SearchScope.ALL,
        help_text=(
            "`mine` leaves out what the caller reaches through a group, a "
            "share or someone else's project."
        ),
    )
    type = ValuesField(
        child=serializers.CharField(),
        required=False,
        help_text="The kinds of result to keep; every kind by default.",
    )
    limit = serializers.IntegerField(
        required=False,
        min_value=1,
        max_value=search_service.MAX_LIMIT,
        default=search_service.DEFAULT_LIMIT,
        help_text=(
            "The most results of each kind. The search is not paged: each "
            "kind answers its best matches."
        ),
    )

    def validate_type(self, slugs):
        _unknown_choices(
            slugs, search_service.search_types(self.context["request"].user)
        )
        return slugs


class CommandSerializer(serializers.Serializer):
    """An entry of the command palette: a page to open or an action to start."""

    name = serializers.CharField()
    icon = serializers.CharField()
    url = serializers.CharField()
    kind = serializers.ChoiceField(choices=("navigate", "action"))
    keywords = serializers.ListField(
        child=serializers.CharField(),
        source="searchable_keywords",
        help_text="The words that find the command: in the reader's language, then in English.",
    )
    order = serializers.IntegerField()
    module = _ModuleField()


class CommandsQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text=(
            "Text the name or a keyword of the command holds. The matches on "
            "a name come first."
        ),
    )
