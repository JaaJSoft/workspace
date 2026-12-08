"""The library ranked by likeness rather than by date: the photos and videos
that look like one of them, and those a text describes
(services/similarity.py).

A ranking is one page, nearest first: past it the matches are no longer
close, so it is never paged. It reads the part of the library its filters
name, and what the caller hid is never in it.
"""

from django.http import Http404
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.generics import ListAPIView
from rest_framework.response import Response

from workspace.common.exceptions import Conflict, Unavailable
from workspace.files.models import File

from ..filters import DescriptionFilter, LibraryFilter, asked_filters
from ..queries import library_files, media_among
from ..serializers import RankedMediaSerializer
from ..services.photo_embeddings import QueryEmbeddingUnavailable
from ..services.similarity import search_by_description, similar_photos
from .context import require_embeddings
from .media import answered_media


class _RankingView(ListAPIView):
    queryset = File.objects.none()
    serializer_class = RankedMediaSerializer
    pagination_class = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_embeddings()

    def get_queryset(self):
        self.asked = asked_filters(self.request, self.filterset_class)
        if self.asked is None:
            return File.objects.none()
        return library_files(self.request.user, self.asked["scope"])

    def rank(self, files):
        """The ``similarity.Match`` rows of *files*, nearest first."""
        raise NotImplementedError

    def list(self, request, *args, **kwargs):
        matches = self.rank(self.filter_queryset(self.get_queryset()))
        found = answered_media(request.user, [m.file_id for m in matches]).in_bulk()
        rows = []
        for match in matches:
            row = found.get(match.file_id)
            if row is not None:
                row.match = match
                rows.append(row)
        return Response(self.get_serializer(rows, many=True).data)


@extend_schema(tags=["Photos - Search"])
@extend_schema_view(
    get=extend_schema(
        summary="List the photos and videos that look like one of them",
        description=(
            "The near-duplicates first, flagged, then about a screen of "
            "similar ones, each once: a video by its closest moment. Never "
            "the photo or video asked about. 409 while it has not been "
            "analyzed yet, 503 when the server does not embed its photos."
        ),
    )
)
class SimilarMediaView(_RankingView):
    filterset_class = LibraryFilter

    def rank(self, files):
        source = media_among(self.request.user, [self.kwargs["uuid"]]).first()
        if source is None:
            raise Http404
        matches = similar_photos(files, source)
        if matches is None:
            raise Conflict(_("This photo or video has not been analyzed yet."))
        return matches


@extend_schema(tags=["Photos - Search"])
@extend_schema_view(
    get=extend_schema(
        summary="List the photos and videos a text describes",
        description=(
            "Ranked by what they show, not by their name: the best match "
            "first, a video by the moment that matches. 503 when the server "
            "does not embed its photos, or when the search cannot run right "
            "now."
        ),
    )
)
class DescribedMediaView(_RankingView):
    filterset_class = DescriptionFilter

    def rank(self, files):
        try:
            return search_by_description(files, self.asked["q"])
        except QueryEmbeddingUnavailable:
            raise Unavailable(
                _("The search could not run right now. Try again in a moment.")
            ) from None
