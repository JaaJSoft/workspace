"""The bytes of an album's photos, served through the album.

A member may see items they cannot open in Files (``queries.album_files``),
so these endpoints serve them after checking the file is an item of that
album the caller sees: a file outside it is a 404 whatever the caller can
open elsewhere. ``files.queries`` and the Files endpoints are never widened.

The helpers at the top are shared with the public link endpoints
(``album_links``), which check a token instead of a membership.
"""

from django.core.files.storage import default_storage
from django.db.models import F
from django.http import FileResponse, Http404, StreamingHttpResponse
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from workspace.common.http_ranges import serve_with_ranges
from workspace.common.views import rows_in_order
from workspace.files.serializers import (
    FileSelectionSerializer,
    ThumbnailQuerySerializer,
)
from workspace.files.services.downloads import edited_download_response, zip_stream
from workspace.files.services.image_edits import downloads_edited
from workspace.files.services.revalidation import PRIVATE, file_etag, not_modified
from workspace.files.services.thumbnails.generation import thumbnail_variant_path
from workspace.files.services.thumbnails.versions import thumbnail_etag

from ..queries import album_files
from ..services.album_renditions import (
    RenditionBusy,
    RenditionUnavailable,
    rendition,
)
from .context import AlbumContextMixin

_BYTES = {200: OpenApiResponse(description="The bytes.")}


def _not_modified_unless_ranged(request, etag):
    """A 304 when the client holds *etag* and asks for the whole of it, else None.

    A Range asks for a slice, not for a revalidation.
    """
    if "HTTP_RANGE" in request.META:
        return None
    return not_modified(request, etag)


def thumbnail_response(request, file_obj, *, cache_control):
    """*file_obj*'s WebP thumbnail at the ``?size=`` asked for, a 400 for a
    size there is none of, or a 404 when it has none."""
    query = ThumbnailQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    if not file_obj.has_thumbnail:
        raise Http404
    etag = thumbnail_etag(file_obj)
    unchanged = not_modified(request, etag, cache_control=cache_control)
    if unchanged:
        return unchanged
    path = thumbnail_variant_path(file_obj.uuid, query.validated_data["size"])
    response = FileResponse(default_storage.open(path, "rb"), content_type="image/webp")
    response["ETag"] = etag
    response["Cache-Control"] = cache_control
    return response


def content_response(request, file_obj, *, attachment=False):
    """*file_obj*'s bytes, inline or as a download, with Range support so a
    video can seek and a download resume."""
    if not file_obj.content:
        raise Http404
    # A download is the photo as everyone sees it; inline, the viewer applies
    # the edit itself.
    if attachment and downloads_edited(file_obj):
        response = edited_download_response(file_obj)
        if response is not None:
            return response
    etag = file_etag(file_obj)
    unchanged = _not_modified_unless_ranged(request, etag)
    if unchanged:
        return unchanged
    try:
        handle = file_obj.content.open("rb")
    except OSError:
        raise Http404 from None
    name = {"attachment_filename" if attachment else "inline_filename": file_obj.name}
    return serve_with_ranges(
        request,
        file_handle=handle,
        file_size=file_obj.size or 0,
        content_type=file_obj.mime_type or "application/octet-stream",
        cache_control=PRIVATE,
        etag=etag,
        **name,
    )


def rendition_response(request, file_obj):
    """What someone who may not download gets inline: the rendition of
    *file_obj* (``services.album_renditions``), never the original; a 404
    when none can be made, a 503 while another request is making it."""
    # Served at the URL of the original to whoever may not download it: a tag
    # of its own, so a browser holding one never revalidates it as the other.
    etag = file_etag(file_obj, variant="rendition")
    unchanged = _not_modified_unless_ranged(request, etag)
    if unchanged:
        return unchanged
    try:
        path, content_type = rendition(file_obj)
    except RenditionUnavailable:
        raise Http404 from None
    except RenditionBusy:
        return Response(
            {"detail": _("This is being prepared. Try again in a moment.")},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={"Retry-After": "5"},
        )
    stem = file_obj.name.rsplit(".", 1)[0]
    extension = path.rsplit(".", 1)[-1]
    return serve_with_ranges(
        request,
        file_handle=default_storage.open(path, "rb"),
        file_size=default_storage.size(path),
        content_type=content_type,
        cache_control=PRIVATE,
        etag=etag,
        inline_filename=f"{stem}.{extension}",
    )


def _arcnames(files):
    """``(file, name)`` pairs naming each file once in an archive: two photos
    called IMG_0001.jpg from two contributors become IMG_0001.jpg and
    IMG_0001 (2).jpg."""
    taken = set()
    for file_obj in files:
        stem, dot, ext = file_obj.name.rpartition(".")
        if not dot:
            stem, ext = file_obj.name, ""
        name, n = file_obj.name, 1
        while name.lower() in taken:
            n += 1
            name = f"{stem} ({n}).{ext}" if dot else f"{stem} ({n})"
        taken.add(name.lower())
        yield file_obj, name


def archive_response(files, title):
    """A zip of *files* streamed as it is built, named after *title*.

    Ordered as the album reads by capture date; a file whose blob is gone is
    left out rather than failing the whole archive.
    """
    ordered = (
        files.exclude(content="")
        .exclude(content__isnull=True)
        .order_by(F("media_item__taken_at").asc(nulls_last=True), "created_at", "uuid")
        .only("uuid", "name", "content", "size")
    )
    stream = zip_stream(_arcnames(ordered.iterator()))
    response = StreamingHttpResponse(stream, content_type="application/zip")
    response["Content-Disposition"] = content_disposition_header(
        True, f"{title or 'album'}.zip"
    )
    return response


class _ItemBytesView(AlbumContextMixin, GenericAPIView):
    """The item of the URL as the caller sees it in the album, or a 404."""

    def item(self):
        files = album_files(self.request.user, self.album).select_related("media_item")
        file_obj = files.filter(pk=self.kwargs["uuid"]).first()
        if file_obj is None:
            raise Http404
        return file_obj


@extend_schema(tags=["Photos - Albums"])
class AlbumItemThumbnailView(_ItemBytesView):
    @extend_schema(
        summary="Thumbnail of a photo of an album",
        parameters=[ThumbnailQuerySerializer],
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        return thumbnail_response(
            request, self.item(), cache_control="private, max-age=3600"
        )


@extend_schema(tags=["Photos - Albums"])
class AlbumItemContentView(_ItemBytesView):
    @extend_schema(
        summary="A photo or a video of an album, inline",
        description=(
            "For the viewer: Range requests let a video seek. A caller the "
            "album does not let download gets a rendition without metadata "
            "instead of the original."
        ),
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        file_obj = self.item()
        if not self.allows("download"):
            return rendition_response(request, file_obj)
        return content_response(request, file_obj)


@extend_schema(tags=["Photos - Albums"])
class AlbumItemDownloadView(_ItemBytesView):
    album_action = "download"

    @extend_schema(
        summary="Download a photo or a video of an album",
        description="Offered by the album's download action.",
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        return content_response(request, self.item(), attachment=True)


@extend_schema(tags=["Photos - Albums"])
class AlbumDownloadView(AlbumContextMixin, GenericAPIView):
    serializer_class = FileSelectionSerializer
    album_kwarg = "uuid"
    album_action = "download"

    @extend_schema(
        summary="Download an album as a zip",
        description="Every photo and video the caller sees in the album, streamed.",
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        return archive_response(album_files(request.user, self.album), self.album.title)

    @extend_schema(
        summary="Download photos of an album as a zip",
        description="`uuids`: photos and videos of the album, as the caller sees it.",
        responses=_BYTES,
    )
    def post(self, request, *args, **kwargs):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        files = album_files(request.user, self.album)
        rows = rows_in_order(files, body.validated_data["uuids"])
        return archive_response(
            files.filter(pk__in=[row.pk for row in rows]), self.album.title
        )
