"""The picture of a video's key frame: what a ranking shows of the moment of
the video that matched (services/photo_embeddings.py)."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.views import APIView

from workspace.common.mixins import CacheControlMixin

from ..models import PhotoEmbedding
from ..queries import ALL, library_files
from .context import require_embeddings
from .faces import stored_webp_response


@extend_schema(tags=["Photos - Search"])
class VideoFrameView(CacheControlMixin, APIView):
    """A key frame of a video the caller can open, as a WebP.

    A frame never changes (new bytes make new frames), so the browser may
    keep it; private, as the video is.
    """

    cache_max_age = 7 * 24 * 3600

    @extend_schema(
        summary="Get a video key frame",
        description="503 when the server does not embed its photos.",
        responses={200: OpenApiResponse(description="A WebP image.")},
    )
    def get(self, request, uuid):
        require_embeddings()
        frame = (
            PhotoEmbedding.objects.filter(
                pk=uuid, file__in=library_files(request.user, ALL)
            )
            .values_list("frame", flat=True)
            .first()
        )
        return stored_webp_response(frame)
