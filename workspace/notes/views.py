from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.generics import ListAPIView

from workspace.files.models import File

from .filters import JournalEntryFilter
from .serializers import JournalEntrySerializer
from .services.journal import journal_entries


@extend_schema(tags=["Notes"])
@extend_schema_view(
    get=extend_schema(
        summary="List the days of the journal that have a note",
        description=(
            "The notes of the caller's Journal folder named after a day "
            "(YYYY-MM-DD.md), oldest first. date_after and date_before narrow "
            "it to a window, a month for a calendar. Other notes of the "
            "folder are not days and are left out."
        ),
    )
)
class JournalEntryListView(ListAPIView):
    queryset = File.objects.none()
    serializer_class = JournalEntrySerializer
    filterset_class = JournalEntryFilter

    def get_queryset(self):
        return journal_entries(self.request.user)
