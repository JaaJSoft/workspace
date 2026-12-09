"""The filters of the module's lists."""

from django import forms
from django.db.models import Q
from django_filters import rest_framework as filters

from workspace.common.datetimes import local_date_range
from workspace.common.filters import (
    BooleanFilter,
    KeyFilter,
    MultiValueFilter,
    OrderingFilter,
    without_none,
)
from workspace.common.search import apply_fulltext
from workspace.files.models import File, FileFavorite, FileTag, Tag
from workspace.files.services.search_index import FILES_FTS
from workspace.people.queries import user_persons
from workspace.users.services.settings import get_user_timezone

from .models import Face, FaceCluster, HiddenFile, MediaItem
from .queries import (
    ALL,
    MINE,
    SHARED,
    album_files,
    confirmed_appearance_files,
    library_files,
    user_albums,
    user_face_clusters,
    with_blur,
    with_hidden_flag,
)

SCOPES = (MINE, SHARED, ALL)


def _named(values, field="name"):
    named = Q()
    for value in values:
        named |= Q(**{f"{field}__fiexact": value})
    return named


class LibraryFilter(filters.FilterSet):
    """Which part of the library a request reads: the scope, a group's folder,
    photos or videos. The rankings take these alone, the list takes more."""

    # A request starts from the scope asked (``asked_filters``).
    scope = filters.ChoiceFilter(
        choices=[(scope, scope) for scope in SCOPES],
        method="keep",
        help_text=(
            "`mine` for the caller's own files, `shared` for what others "
            "shared with them, `all` (the default) for both and their groups'."
        ),
    )
    group = MultiValueFilter(
        child=forms.IntegerField(),
        method="in_groups",
        help_text="The folder of a group the caller is in.",
    )
    group_name = KeyFilter(method="in_groups_named")
    type = MultiValueFilter(
        field_name="media_item__media_type",
        child=forms.ChoiceField(choices=MediaItem.MediaType.choices),
    )

    class Meta:
        model = File
        fields = []

    def keep(self, queryset, name, value):
        return queryset

    def _groups(self, condition):
        return self.request.user.groups.filter(condition).values("pk")

    def in_groups(self, queryset, name, values):
        return queryset.filter(group_id__in=self._groups(Q(pk__in=values)))

    def in_groups_named(self, queryset, name, values):
        return queryset.filter(group_id__in=self._groups(_named(values)))


class MediaFilter(LibraryFilter):
    q = filters.CharFilter(
        method="search",
        help_text="Text of the file's name. The best matches come first.",
    )
    tag = MultiValueFilter(child=forms.UUIDField(), method="tagged")
    tag_name = KeyFilter(method="tagged_named")
    person = MultiValueFilter(
        child=forms.UUIDField(),
        method="showing",
        help_text="A contact the caller named a face cluster after.",
    )
    cluster = MultiValueFilter(child=forms.UUIDField(), method="in_clusters")
    album = MultiValueFilter(child=forms.UUIDField(), method="in_albums")
    album_name = KeyFilter(method="in_albums_named")
    favorite = BooleanFilter(method="favorites")
    hidden = BooleanFilter(
        method="keep",
        help_text=(
            "What the caller hid from their library is left out unless "
            "`true` asks for it alone."
        ),
    )
    include_hidden = BooleanFilter(
        method="keep", help_text="Lists what the caller hid along with the rest."
    )
    blurred = BooleanFilter(
        method="blurred_only",
        help_text=(
            "What the caller's blur preference blurs (`is_blurred`): `false` "
            "leaves it out, `true` lists it alone."
        ),
    )
    has_location = BooleanFilter(method="located")
    # Two filters rather than a range: a day that cannot be read is refused
    # under the parameter that held it.
    taken_after = filters.DateFilter(
        method="from_day",
        help_text="Taken that day or later, in the caller's timezone.",
    )
    taken_before = filters.DateFilter(
        method="to_day",
        help_text="Taken that day or earlier, in the caller's timezone.",
    )
    ordering = OrderingFilter(
        fields={"taken_at": "media_item__taken_at", "name": "name"},
        tie_break=("-created_at", "-uuid"),
    )

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        asked = self.form.cleaned_data
        if asked.get("hidden"):
            return queryset.filter(is_hidden=True)
        if asked.get("hidden") is False or not asked.get("include_hidden"):
            return queryset.filter(is_hidden=False)
        return queryset

    def blurred_only(self, queryset, name, value):
        return with_blur(self.request.user, queryset, value)

    def _tagged(self, queryset, tags):
        # A subquery rather than a join: a file carrying two of the tags
        # would otherwise come back twice.
        held = FileTag.objects.filter(tag__in=tags)
        return queryset.filter(pk__in=held.values("file_id"))

    def tagged(self, queryset, name, values):
        own = Tag.objects.filter(owner=self.request.user, pk__in=values)
        return self._tagged(queryset, own)

    def tagged_named(self, queryset, name, values):
        own = Tag.objects.filter(_named(values), owner=self.request.user)
        return self._tagged(queryset, own)

    def _with_faces_of(self, clusters):
        return Q(pk__in=Face.objects.filter(cluster__in=clusters).values("file_id"))

    def showing(self, queryset, name, values):
        user = self.request.user
        persons = list(user_persons(user).filter(pk__in=values))
        clusters = user_face_clusters(user).filter(person__in=persons)
        shown = self._with_faces_of(clusters.values("pk"))
        # And the photos where the caller said someone found by their body
        # is that person.
        for person in persons:
            shown |= Q(pk__in=confirmed_appearance_files(user, person))
        return queryset.filter(shown)

    def in_clusters(self, queryset, name, values):
        clusters = user_face_clusters(self.request.user).filter(pk__in=values)
        return queryset.filter(self._with_faces_of(clusters.values("pk")))

    def _in_albums(self, queryset, albums):
        held = Q(pk__in=[])
        for album in albums:
            held |= Q(pk__in=album_files(self.request.user, album).values("pk"))
        return queryset.filter(held)

    def in_albums(self, queryset, name, values):
        return self._in_albums(
            queryset, user_albums(self.request.user).filter(pk__in=values)
        )

    def in_albums_named(self, queryset, name, values):
        return self._in_albums(
            queryset, user_albums(self.request.user).filter(_named(values, "title"))
        )

    def favorites(self, queryset, name, value):
        starred = FileFavorite.objects.filter(owner=self.request.user)
        condition = Q(pk__in=starred.values("file_id"))
        return queryset.filter(condition if value else ~condition)

    def located(self, queryset, name, value):
        placed = Q(
            media_item__latitude__isnull=False, media_item__longitude__isnull=False
        )
        return queryset.filter(placed if value else ~placed)

    def _day(self, day):
        # The caller's own zone, whatever zone is active when the filter runs.
        return local_date_range(day, day, get_user_timezone(self.request.user))

    def from_day(self, queryset, name, day):
        start, _end = self._day(day)
        return queryset.filter(media_item__taken_at__gte=start)

    def to_day(self, queryset, name, day):
        _start, end = self._day(day)
        return queryset.filter(media_item__taken_at__lt=end)

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        return apply_fulltext(queryset, value, index=FILES_FTS).order_by(
            "-search_rank", "-created_at", "-uuid"
        )


def asked_filters(request, filterset_class):
    """What a request asks for through *filterset_class*, cleaned, its scope
    ``all`` by default: only that one reads everything the caller can open.
    None when the request is malformed, refused by the filter backend next."""
    asked = filterset_class(data=request.query_params, request=request).form
    if not asked.is_valid():
        return None
    return {**asked.cleaned_data, "scope": asked.cleaned_data.get("scope") or ALL}


def listed_media(request):
    """The photos and videos a list request reads from, before its filters
    apply, carrying ``is_hidden``."""
    asked = asked_filters(request, MediaFilter)
    if asked is None:
        return File.objects.none()
    user = request.user
    return with_hidden_flag(user, library_files(user, asked["scope"], hidden=None))


class DescriptionFilter(LibraryFilter):
    q = filters.CharFilter(
        method="keep",
        required=True,
        help_text="What the photos show, in words: a place, an object, a scene.",
    )


class ClusterFilter(filters.FilterSet):
    hidden = BooleanFilter(field_name="hidden")
    person = MultiValueFilter(
        child=forms.UUIDField(), allow_none=True, method="named_after"
    )

    class Meta:
        model = FaceCluster
        fields = []

    def named_after(self, queryset, name, values):
        # A contact the caller can no longer see names nothing to them.
        held, unnamed = without_none(values)
        condition = Q(person_visible=True, person_id__in=held)
        if unnamed:
            condition |= Q(person_visible=False)
        return queryset.filter(condition)


class FaceFilter(filters.FilterSet):
    media = MultiValueFilter(field_name="file_id", child=forms.UUIDField())
    cluster = MultiValueFilter(
        field_name="cluster_id", child=forms.UUIDField(), allow_none=True
    )

    class Meta:
        model = Face
        fields = []


class HiddenFilter(filters.FilterSet):
    type = MultiValueFilter(
        child=forms.ChoiceField(choices=[("folder", "folder"), ("media", "media")]),
        method="of_type",
    )

    class Meta:
        model = HiddenFile
        fields = []

    def of_type(self, queryset, name, values):
        folder = Q(file__node_type=File.NodeType.FOLDER)
        kept = Q(pk__in=[])
        if "folder" in values:
            kept |= folder
        if "media" in values:
            kept |= ~folder
        return queryset.filter(kept)
