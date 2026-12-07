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
    MailLabel,
    MailMessage,
    MailMessageLabel,
    MailRule,
)
from .queries import user_folders, user_labels
from .search import fts_messages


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


class LabelFilter(_OfAccount):
    class Meta:
        model = MailLabel
        fields = []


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


class MessageFilter(_OfAccount):
    q = filters.CharFilter(
        method="search",
        help_text="Text of the message. The best matches come first.",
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

    def _in_groups(self, queryset, folders):
        """The messages of *folders* and of the folders merged into them, or
        into the folder they are themselves merged into."""
        roots = {folder.alias_of_id or folder.pk for folder in folders}
        merged = MailFolder.objects.filter(alias_of__in=roots).values_list(
            "pk", flat=True
        )
        # Ids rather than a condition on the joined folder table, which no
        # index of the messages can serve.
        return queryset.filter(folder_id__in=[*roots, *merged])

    def in_folders(self, queryset, name, values):
        folders = user_folders(self.request.user).filter(pk__in=values)
        return self._in_groups(queryset, folders)

    def _labelled(self, queryset, labels):
        # A subquery rather than a join: a message holding two of the labels
        # would otherwise come back twice.
        held = MailMessageLabel.objects.filter(label__in=labels)
        return queryset.filter(pk__in=held.values("message_id"))

    def with_labels(self, queryset, name, values):
        return self._labelled(queryset, values)

    def with_labels_named(self, queryset, name, values):
        named = Q()
        for value in values:
            named |= Q(name__fiexact=value)
        return self._labelled(queryset, user_labels(self.request.user).filter(named))

    def in_folders_named(self, queryset, name, values):
        named = Q()
        for value in values:
            named |= Q(name__fiexact=value) | Q(display_name__fiexact=value)
        folders = user_folders(self.request.user).filter(named)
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

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        return fts_messages(queryset, value).order_by("-search_rank", "-date", "-uuid")
