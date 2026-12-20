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
    TextSearchFilter,
)
from workspace.users.services.settings import get_user_timezone

from .models import (
    MailCorrespondent,
    MailFolder,
    MailMessage,
    MailRule,
)
from .queries import merged_group_ids, user_folders, user_labels
from .search import fts_messages
from .services.search_query import (
    QueryError,
    labelled,
    named_folders,
    named_labels,
    narrow,
    parse_query,
)


class _OfAccount(filters.FilterSet):
    """What every list of rows that belong to an account takes."""

    account = MultiValueFilter(child=forms.UUIDField())
    account_email = KeyFilter(field_name="account__email")


class FolderFilter(_OfAccount):
    type = MultiValueFilter(
        field_name="folder_type",
        child=forms.ChoiceField(choices=MailFolder.FolderType.choices),
    )
    include_hidden = BooleanFilter(
        method="keep", help_text="The folders the caller hid are left out without it."
    )
    include_aliases = BooleanFilter(
        method="keep",
        help_text="The folders merged into another one are left out without it.",
    )

    class Meta:
        model = MailFolder
        fields = []

    def keep(self, queryset, name, value):
        return queryset

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        asked = self.form.cleaned_data
        if not asked.get("include_hidden"):
            queryset = queryset.filter(is_hidden=False)
        if not asked.get("include_aliases"):
            queryset = queryset.filter(alias_of__isnull=True)
        return queryset


class CorrespondentFilter(_OfAccount):
    q = TextSearchFilter(fields=("email", "name"))
    ordering = OrderingFilter(
        fields={
            "message_count": "message_count",
            "last_message_at": "last_message_at",
            "email": "email",
        },
        tie_break=("email", "uuid"),
    )

    class Meta:
        model = MailCorrespondent
        fields = []


class RuleFilter(_OfAccount):
    enabled = BooleanFilter(field_name="is_enabled")

    class Meta:
        model = MailRule
        fields = []


class MailQueryField(forms.CharField):
    """The search box's query, read into its operators and its words."""

    def clean(self, value):
        value = super().clean(value)
        if not value or not value.strip():
            return None
        try:
            return parse_query(value)
        except QueryError as error:
            raise forms.ValidationError(str(error)) from None


class MailQueryFilter(filters.CharFilter):
    """A string in the schema, a MailQuery once read."""

    field_class = MailQueryField


# What a list that names no place leaves out.
_SET_ASIDE = Q(is_hidden=True) | Q(
    folder_type__in=[MailFolder.FolderType.SPAM, MailFolder.FolderType.TRASH]
)
_PLACES = ("folder", "folder_name", "folder_type", "label", "label_name")


class MessageFilter(_OfAccount):
    """A list that names no folder or label, by a parameter or by `in:` or
    `label:` in `q`, is every folder of every account but Spam, Trash and the
    folders the caller hid."""

    q = MailQueryFilter(
        method="search",
        help_text=(
            "Text of the message, the best matches first. It takes operators "
            "among its words: `from:` and `to:` (part of an address or a "
            "name), `has:attachment`, `is:unread`, `is:starred`, `after:` and "
            "`before:` (a day, `2026-12-31`, in the caller's timezone, "
            "inclusive), `label:` and `in:` (a folder by its path, the name it "
            "shows or its kind: `in:sent`). A value holding spaces is quoted: "
            '`from:"Alice Martin"`. `from:`, `to:`, `label:` or `in:` twice '
            "matches either value; every `has:` and `is:` must hold."
        ),
    )
    folder = MultiValueFilter(
        child=forms.UUIDField(),
        method="in_folders",
        help_text="A folder stands for itself and every folder merged into it.",
    )
    folder_name = KeyFilter(
        method="in_folders_named",
        help_text="By the whole path of the mailbox, or by the name it shows.",
    )
    folder_type = MultiValueFilter(
        field_name="folder__folder_type",
        child=forms.ChoiceField(choices=MailFolder.FolderType.choices),
        help_text="`inbox` lists the Inbox of every account at once.",
    )
    label = MultiValueFilter(child=forms.UUIDField(), method="with_labels")
    label_name = KeyFilter(method="with_labels_named")
    read = BooleanFilter(field_name="is_read")
    starred = BooleanFilter(field_name="is_starred")
    has_attachments = BooleanFilter(field_name="has_attachments")
    # Two filters rather than a range: a day that cannot be read is refused
    # under the parameter that held it.
    date_after = filters.DateFilter(
        method="from_day",
        help_text="Dated that day or later, in the caller's timezone.",
    )
    date_before = filters.DateFilter(
        method="to_day",
        help_text="Dated that day or earlier, in the caller's timezone.",
    )
    ordering = OrderingFilter(fields={"date": "date"}, tie_break=("-uuid",))

    class Meta:
        model = MailMessage
        fields = []

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        asked = self.form.cleaned_data
        query = asked.get("q")
        if any(asked.get(place) for place in _PLACES) or (
            query and query.names_a_place
        ):
            return queryset
        set_aside = user_folders(self.request.user).filter(_SET_ASIDE)
        return queryset.exclude(folder_id__in=merged_group_ids(set_aside))

    def _in_groups(self, queryset, folders):
        """The messages of *folders* and of the folders merged into them, or
        into the folder they are themselves merged into."""
        return queryset.filter(folder_id__in=merged_group_ids(folders))

    def in_folders(self, queryset, name, values):
        folders = user_folders(self.request.user).filter(pk__in=values)
        return self._in_groups(queryset, folders)

    def with_labels(self, queryset, name, values):
        return labelled(queryset, values)

    def with_labels_named(self, queryset, name, values):
        return labelled(queryset, named_labels(user_labels(self.request.user), values))

    def in_folders_named(self, queryset, name, values):
        folders = named_folders(user_folders(self.request.user), values)
        return self._in_groups(queryset, folders)

    def _day(self, day):
        # The caller's own zone, whatever zone is active when the filter runs.
        return local_date_range(day, day, get_user_timezone(self.request.user))

    def from_day(self, queryset, name, day):
        start, _end = self._day(day)
        return queryset.filter(date__gte=start)

    def to_day(self, queryset, name, day):
        _start, end = self._day(day)
        return queryset.filter(date__lt=end)

    def search(self, queryset, name, query):
        user = self.request.user
        queryset = narrow(
            queryset,
            query,
            folders=user_folders(user),
            labels=user_labels(user),
            tz=get_user_timezone(user),
        )
        if not query.text:
            return queryset
        found = fts_messages(queryset, query.text)
        return found.order_by("-search_rank", "-date", "-uuid")
