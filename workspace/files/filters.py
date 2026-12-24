"""The filters of the module's lists."""

from django import forms
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone
from django_filters import rest_framework as filters

from workspace.common.filters import (
    BooleanFilter,
    KeyFilter,
    MultiValueFilter,
    OrderingFilter,
    TextSearchFilter,
    without_none,
)
from workspace.common.search import apply_fulltext

from .models import (
    File,
    FileFavorite,
    FileShare,
    FileShareLink,
    FileTag,
    Tag,
    name_forms,
)
from .queries import (
    full_path_q,
    reachable_files,
    shared_files_qs,
    tree_folders,
    user_files_qs,
    user_group_files_qs,
)
from .services.search_index import FILES_FTS

MINE = "mine"
SHARED = "shared"
GROUPS = "groups"
ALL = "all"
SCOPES = (MINE, SHARED, GROUPS, ALL)

SORTABLE = {
    "name": Lower("name"),
    "created_at": "created_at",
    "updated_at": "updated_at",
    "size": "size",
}


def _named(values, field="name"):
    named = Q()
    for value in values:
        named |= Q(**{f"{field}__fiexact": value})
    return named


class NodeFilter(filters.FilterSet):
    """What every list of files and folders can be narrowed by."""

    q = filters.CharFilter(
        method="search",
        help_text=(
            "Text of the name and, for text formats, of the content. The "
            "best matches come first unless `ordering` says otherwise."
        ),
    )
    name = filters.CharFilter(
        method="named",
        strip=False,
        help_text="The exact name, taken as sent.",
    )
    node_type = MultiValueFilter(child=forms.ChoiceField(choices=File.NodeType.choices))
    type = MultiValueFilter(help_text="A file type: `pdf`, `markdown`, `image`...")
    owner = MultiValueFilter(
        field_name="owner_id", child=forms.IntegerField(), allow_me=True
    )
    owner_username = KeyFilter(field_name="owner__username")
    group = MultiValueFilter(
        child=forms.IntegerField(),
        allow_none=True,
        method="in_groups",
        help_text="The folder of a group the caller is in.",
    )
    group_name = KeyFilter(method="in_groups_named")

    class Meta:
        model = File
        fields = []

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        return apply_fulltext(queryset, value, index=FILES_FTS).order_by(
            "-search_rank", "-updated_at", "pk"
        )

    def named(self, queryset, name, value):
        # Only the composed form is stored, but a node named before names
        # were composed can still hold the other one.
        return queryset.filter(name__in=name_forms(value))

    def _groups(self, condition):
        return self.request.user.groups.filter(condition).values("pk")

    def in_groups(self, queryset, name, values):
        held, personal = without_none(values)
        condition = Q(group_id__in=self._groups(Q(pk__in=held)))
        if personal:
            condition |= Q(group__isnull=True)
        return queryset.filter(condition)

    def in_groups_named(self, queryset, name, values):
        return queryset.filter(group_id__in=self._groups(_named(values)))


class _CallerMarks:
    """The filters on what the caller put on a node: their tags, their star."""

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

    def favorites(self, queryset, name, value):
        starred = FileFavorite.objects.filter(owner=self.request.user)
        condition = Q(pk__in=starred.values("file_id"))
        return queryset.filter(condition if value else ~condition)


class FileFilter(_CallerMarks, NodeFilter):
    scope = filters.ChoiceFilter(
        choices=[(scope, scope) for scope in SCOPES],
        method="in_scope",
        help_text=(
            "`mine` for the caller's personal files, `groups` for their "
            "groups' folders, `shared` for what others shared with them, "
            "`all` (the default) for everything they can open."
        ),
    )
    parent = MultiValueFilter(
        child=forms.UUIDField(),
        allow_none=True,
        method="children_of",
        help_text=(
            "The folder a node sits in. `none` for the roots as the caller "
            "sees them: a file that only reached them through a share has "
            "no parent of theirs."
        ),
    )
    ancestor = filters.UUIDFilter(
        method="below",
        help_text="A folder: everything below it, at any depth.",
    )
    exclude_ancestor = filters.UUIDFilter(
        method="not_below",
        help_text="A folder to leave out, with everything below it.",
    )
    tag = MultiValueFilter(child=forms.UUIDField(), method="tagged")
    tag_name = KeyFilter(method="tagged_named")
    favorite = BooleanFilter(method="favorites")
    # Last: an explicit order wins over the relevance order of `q`.
    ordering = OrderingFilter(fields=SORTABLE)

    def in_scope(self, queryset, name, scope):
        user = self.request.user
        if scope == MINE:
            return queryset.filter(owner=user, group__isnull=True)
        if scope == GROUPS:
            return queryset.filter(group__in=user.groups.all())
        if scope == SHARED:
            return queryset.filter(pk__in=shared_files_qs(user).values("pk"))
        return queryset

    def children_of(self, queryset, name, values):
        # The folders above a node reached through a share are its owner's:
        # it reads as a root, and is in no folder the caller can name.
        folders, roots = without_none(values)
        own = full_path_q(self.request.user)
        condition = Q(parent_id__in=folders) & own
        if roots:
            condition |= Q(parent__isnull=True) | ~own
        return queryset.filter(condition)

    def _folder(self, uuid):
        return next(iter(tree_folders(self.request.user, [uuid])), None)

    def below(self, queryset, name, value):
        folder = self._folder(value)
        if folder is None:
            return queryset.none()
        return queryset.filter(folder._descendant_filter(include_self=False))

    def not_below(self, queryset, name, value):
        folder = self._folder(value)
        if folder is None:
            return queryset
        return queryset.exclude(folder._descendant_filter())


def listed_nodes(request):
    """The live nodes a list request reads from, before its filters apply.

    Everything the caller can open, or the part of it the request already
    names: listing all of it reads their whole library, which a request for
    one folder, one subtree or one space need not pay. Whatever comes back is
    within what they can open, so a filter left unapplied would leak nothing.
    """
    user = request.user
    asked = FileFilter(data=request.query_params, request=request).form
    # Refused by the filter backend next: nothing will be listed.
    if not asked.is_valid():
        return File.objects.none()
    values = asked.cleaned_data
    folders, roots = without_none(values.get("parent") or [])
    if folders and not roots:
        return File.objects.filter(
            full_path_q(user),
            parent__in=tree_folders(user, folders),
            deleted_at__isnull=True,
        )
    if values.get("ancestor"):
        folder = next(iter(tree_folders(user, [values["ancestor"]])), None)
        if folder is None:
            return File.objects.none()
        return File.objects.filter(
            folder._descendant_filter(include_self=False), deleted_at__isnull=True
        )
    scope = values.get("scope")
    if scope == MINE:
        return user_files_qs(user)
    if scope == GROUPS:
        return user_group_files_qs(user)
    if scope == SHARED:
        return shared_files_qs(user)
    return reachable_files(user)


class TrashFilter(NodeFilter):
    parent = MultiValueFilter(
        field_name="parent_id", child=forms.UUIDField(), allow_none=True
    )
    ordering = OrderingFilter(fields={**SORTABLE, "deleted_at": "deleted_at"})


class ListingFilter(_CallerMarks, filters.FilterSet):
    """What the file browser's toolbar narrows a listing by.

    The page's own query string, read next to the listing it narrows (a
    folder, a tag, favorites...): ``q`` is a fragment of the name, as typed in
    the toolbar, never the content search of the API's ``q``. ``tag`` already
    names the tag a listing shows, so the toolbar's tags are ``with_tag``.
    """

    q = TextSearchFilter(fields=("name",))
    node_type = MultiValueFilter(child=forms.ChoiceField(choices=File.NodeType.choices))
    favorite = BooleanFilter(method="favorites")
    with_tag = MultiValueFilter(child=forms.UUIDField(), method="tagged")

    class Meta:
        model = File
        fields = []


def listing_filters(*, q="", node_type=(), favorite=None, with_tag=(), ordering=""):
    """The query string a listing reads for these values, for one named in a
    body rather than in an address: ``ListingFilter``'s, and its order."""
    query = {}
    if ordering:
        query["ordering"] = ordering
    if q:
        query["q"] = q
    if node_type:
        query["node_type"] = ",".join(node_type)
    if favorite is not None:
        query["favorite"] = "true" if favorite else "false"
    if with_tag:
        query["with_tag"] = ",".join(str(tag) for tag in with_tag)
    return query


class FileShareFilter(filters.FilterSet):
    user = MultiValueFilter(
        field_name="shared_with", child=forms.IntegerField(), allow_me=True
    )
    user_username = KeyFilter(field_name="shared_with__username")

    class Meta:
        model = FileShare
        fields = []


class SentShareFilter(filters.FilterSet):
    q = TextSearchFilter(
        fields=(
            "file__name",
            "shared_with__username",
            "shared_with__first_name",
            "shared_with__last_name",
            "shared_with_group__name",
            "shared_with_project__name",
        ),
        help_text=(
            "A fragment of the file's name, or of the name of the user, the "
            "group or the project it is shared with."
        ),
    )
    file = MultiValueFilter(field_name="file_id", child=forms.UUIDField())
    user = MultiValueFilter(field_name="shared_with_id", child=forms.IntegerField())
    user_username = KeyFilter(field_name="shared_with__username")
    group = MultiValueFilter(
        field_name="shared_with_group_id", child=forms.IntegerField()
    )
    group_name = KeyFilter(field_name="shared_with_group__name")
    project = MultiValueFilter(
        field_name="shared_with_project_id", child=forms.UUIDField()
    )
    project_key = KeyFilter(field_name="shared_with_project__key")
    permission = MultiValueFilter(
        child=forms.ChoiceField(choices=FileShare.Permission.choices)
    )
    ordering = OrderingFilter(fields={"created_at": "created_at"})

    class Meta:
        model = FileShare
        fields = []


class ShareLinkFilter(filters.FilterSet):
    q = TextSearchFilter(
        fields=("file__name",),
        help_text="A fragment of the name of the file or the folder.",
    )
    file = MultiValueFilter(field_name="file_id", child=forms.UUIDField())
    mode = MultiValueFilter(child=forms.ChoiceField(choices=FileShareLink.Mode.choices))
    expired = BooleanFilter(
        method="past_expiry",
        help_text="A link without an expiry never expires.",
    )
    has_password = BooleanFilter(method="protected")
    ordering = OrderingFilter(
        fields={
            "created_at": "created_at",
            "expires_at": "expires_at",
            "last_accessed_at": "last_accessed_at",
            "view_count": "view_count",
        }
    )

    class Meta:
        model = FileShareLink
        fields = []

    def past_expiry(self, queryset, name, value):
        now = timezone.now()
        if value:
            return queryset.filter(expires_at__lte=now)
        return queryset.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))

    def protected(self, queryset, name, value):
        return queryset.exclude(password="") if value else queryset.filter(password="")
