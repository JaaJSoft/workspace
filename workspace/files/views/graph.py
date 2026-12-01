"""The files a user can see and the links between them, as a graph."""

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from ..serializers import FileGraphQuerySerializer, FileGraphSerializer
from ..services.graph import build_file_graph


@extend_schema(tags=["Files"])
class FileGraphView(APIView):
    """A computed view, never paged: a graph is drawn whole."""

    @extend_schema(
        summary="The files and the links between them",
        description=(
            "`nodes` are files, `edges` the links one of them holds to "
            "another, both ends among the nodes. A node linked only to "
            "files the filters left out stands alone."
        ),
        parameters=[FileGraphQuerySerializer],
        responses={200: FileGraphSerializer},
    )
    def get(self, request):
        query = FileGraphQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        asked = query.validated_data
        graph = build_file_graph(
            request.user,
            scope=asked["scope"],
            file_type=asked.get("type"),
            under=asked.get("ancestor"),
            exclude_descendants_of=asked.get("exclude_ancestor"),
            favorites=asked["favorite"],
            search=asked.get("q"),
            tags=asked.get("tag"),
            attachments=asked["include_attachments"],
        )
        return Response(FileGraphSerializer(graph, context={"request": request}).data)
