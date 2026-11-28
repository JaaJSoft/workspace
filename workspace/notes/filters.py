from django_filters import rest_framework as filters

from workspace.files.models import File

from .services.journal import journal_entry_name


class JournalEntryFilter(filters.FilterSet):
    date = filters.DateFromToRangeFilter(method="filter_date")

    class Meta:
        model = File
        fields = []

    def filter_date(self, queryset, name, value):
        # The entries are the names of fixed width JOURNAL_ENTRY_NAME keeps,
        # so comparing names compares days. The bounds come as the first and
        # last instants of their day: only the day is a name.
        if value.start is not None:
            queryset = queryset.filter(name__gte=journal_entry_name(value.start.date()))
        if value.stop is not None:
            queryset = queryset.filter(name__lte=journal_entry_name(value.stop.date()))
        return queryset
