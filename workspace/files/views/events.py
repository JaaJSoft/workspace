"""What happened to a file or a folder, newest first."""

from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.generics import ListAPIView

from ..models import FileEvent
from ..serializers import FileEventSerializer
from ..services.events import events_for_file, readable_events
from .context import NodeMixin


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(
        summary="List the events of a file",
        description=(
            "Creations, renames, moves, shares, trashing and restoring, "
            "newest first. Reads are not recorded. Someone the file is "
            "shared with sees less of it than who manages it."
        ),
    )
)
class FileEventListView(NodeMixin, ListAPIView):
    queryset = FileEvent.objects.none()
    serializer_class = FileEventSerializer
    node_kwarg = "file_uuid"

    def get_queryset(self):
        return events_for_file(self.node, self.permission).order_by(
            "-created_at", "-pk"
        )

    def paginate_queryset(self, queryset):
        page = super().paginate_queryset(queryset)
        return readable_events(page, self.permission)
