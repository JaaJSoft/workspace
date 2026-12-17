"""The bytes of a file: read inline, replaced, downloaded, and its thumbnail.

A node's path answers JSON; these routes answer what it holds. The reads
also serve a trashed file, for the previews of the trash.
"""

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.utils import translation
from django.utils.cache import parse_etags
from django.utils.translation import gettext as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.exceptions import (
    NotFound,
    PermissionDenied,
    UnsupportedMediaType,
    ValidationError,
)
from rest_framework.generics import GenericAPIView
from rest_framework.parsers import FileUploadParser
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.http_ranges import (
    parse_byte_range,
    safe_filename,
    serve_inline,
    stream_range,
)
from workspace.common.stored_content import is_active_content, protect_stored_content
from workspace.notifications.services.notifications import notify
from workspace.users.services.settings import get_user_language

from ..metrics import FILES_DOWNLOAD_BYTES
from ..models import File
from ..queries import FilePermission, can_access
from ..serializers import (
    FileContentStale,
    FileSelectionSerializer,
    FileSerializer,
    ThumbnailQuerySerializer,
    content_write_refusals,
    ensure_unlocked,
)
from ..services.content_writes import update_content
from ..services.downloads import (
    edited_download_response,
    folder_entries,
    signed_redirect,
    zip_stream,
)
from ..services.image_edits import downloads_edited
from ..services.locking import precondition_hash
from ..services.scanning.policy import exclude_blocked
from ..services.thumbnails.generation import thumbnail_variant_path
from .context import (
    NodeMixin,
    answered_node,
    named_nodes,
    queried_live_nodes,
    refuse_quarantined,
)

PRIVATE = "private, no-cache"


def file_etag(file_obj):
    """The quoted ``ETag`` of *file_obj*'s current version."""
    return f'"{file_obj.version_tag()}"'


def not_modified(request, file_obj, *, cache_control=PRIVATE):
    """A 304 when the client already holds this version, else None.

    The comparison is weak (RFC 9110 section 13.1.2): the compression
    middleware hands a compressed body out under ``W/`` and this tag, and the
    browser sends it back as it got it. ``*`` is left to the middleware, which
    only answers it for a response that exists: a row can stand before its
    bytes do (a WebDAV upload in progress).
    """
    etag = file_etag(file_obj)
    held = parse_etags(request.META.get("HTTP_IF_NONE_MATCH", ""))
    if etag not in {tag.removeprefix("W/") for tag in held}:
        return None
    response = HttpResponse(status=304)
    response["ETag"] = etag
    response["Cache-Control"] = cache_control
    return response


def _require_file(node):
    if node.node_type != File.NodeType.FILE:
        raise ValidationError({"detail": _("Only a file has content.")})


class RawContentParser(FileUploadParser):
    """The body is the file, whatever its type, with no name to give."""

    media_type = "*/*"

    def get_filename(self, stream, media_type, parser_context):
        return "content"


@extend_schema(tags=["Files"])
class FileContentView(NodeMixin, APIView):
    include_trashed = True
    parser_classes = [RawContentParser]

    @staticmethod
    def _present(response, file_obj, content_type):
        """*response*, carrying the bytes of *file_obj*, to view in the page,
        or to download when its type would run as a page of the app."""
        if is_active_content(content_type):
            response["Content-Disposition"] = (
                f'attachment; filename="{safe_filename(file_obj.name)}"'
            )
        else:
            serve_inline(response, file_obj.name)
        return protect_stored_content(response, content_type)

    @extend_schema(
        summary="Get the content of a file",
        description="The bytes, to show in a page. Takes a `Range`.",
        responses={
            (200, "*/*"): OpenApiTypes.BINARY,
            (206, "*/*"): OpenApiTypes.BINARY,
            304: None,
        },
    )
    def get(self, request, uuid):
        file_obj = self.node
        _require_file(file_obj)
        refuse_quarantined(file_obj)
        if not file_obj.content:
            raise NotFound(_("This file has no content."))

        content_type = file_obj.mime_type or "application/octet-stream"
        # A Range asks for a slice, not for a cache revalidation.
        range_header = request.META.get("HTTP_RANGE")
        if not range_header:
            unchanged = not_modified(request, file_obj)
            if unchanged:
                # A browser replaces the headers of its cached copy with those
                # of the 304, so a copy cached under other headers picks these up.
                return self._present(unchanged, file_obj, content_type)

        redirect = signed_redirect(request, file_obj, attachment=False)
        if redirect is not None:
            return redirect

        if range_header:
            file_size = file_obj.size or file_obj.content.size
            parsed = parse_byte_range(range_header, file_size)
            if parsed is None:
                response = HttpResponse(status=416)
                response["Content-Range"] = f"bytes */{file_size}"
                response["Accept-Ranges"] = "bytes"
                return response
            start, end = parsed
            response = StreamingHttpResponse(
                stream_range(file_obj.content.open("rb"), start, end),
                status=206,
                content_type=content_type,
            )
            response["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            response["Content-Length"] = str(end - start + 1)
            response["Accept-Ranges"] = "bytes"
            self._present(response, file_obj, content_type)
            # No ETag on a 206: ConditionalGetMiddleware would turn it into a
            # 304 whenever the client sends both Range and If-None-Match
            # (Chrome does), starving the player.
            response["Cache-Control"] = PRIVATE
            FILES_DOWNLOAD_BYTES.inc(end - start + 1)
            return response

        # FileResponse closes the handle once the body is sent.
        response = FileResponse(
            file_obj.content.open("rb"), content_type=content_type, as_attachment=False
        )
        self._present(response, file_obj, content_type)
        response["Accept-Ranges"] = "bytes"
        response["ETag"] = file_etag(file_obj)
        response["Cache-Control"] = PRIVATE
        if file_obj.size:
            FILES_DOWNLOAD_BYTES.inc(file_obj.size)
        return response

    @extend_schema(
        summary="Replace the content of a file",
        description=(
            "The body is the new content, as raw bytes. Needs the right to "
            "write. `If-Match` with the `content_hash` the caller started "
            "from refuses the write with a 412 when the file changed since; "
            "without it the last write wins. 423 while someone else holds "
            "the lock."
        ),
        request={"*/*": OpenApiTypes.BINARY},
        responses={
            200: FileSerializer,
            412: OpenApiResponse(description="The file changed since it was loaded."),
            423: OpenApiResponse(description="Someone else holds the lock."),
        },
    )
    def put(self, request, uuid):
        user = request.user
        file_obj = self.node
        if file_obj.deleted_at is not None:
            raise NotFound()
        if self.permission < FilePermission.WRITE:
            raise PermissionDenied()
        _require_file(file_obj)
        # The body is stored as it comes: a form would be kept whole, its
        # boundaries and headers around the bytes its sender meant.
        if request.content_type.startswith("multipart/"):
            raise UnsupportedMediaType(request.content_type)
        ensure_unlocked(user, file_obj)
        # The early answer, before a byte is stored. The write below asks
        # again in its own statement, which is what holds between two writers.
        expected = precondition_hash(request)
        if expected is not None and file_obj.content_hash != expected:
            raise FileContentStale(
                {
                    "detail": FileContentStale.default_detail,
                    "content_hash": file_obj.content_hash,
                }
            )
        # A request without a body never reaches the parser: an empty file.
        content = request.data.get("file") or ContentFile(b"", name=file_obj.name)
        with content_write_refusals():
            update_content(
                file_obj,
                content,
                name=file_obj.name,
                acting_user=user,
                expected_hash=expected,
                edit=True,
            )
        if self.permission == FilePermission.WRITE:
            self._tell_owner(file_obj, user)
        saved = answered_node(user, file_obj.pk)
        return Response(FileSerializer(saved, context={"request": request}).data)

    @staticmethod
    def _tell_owner(file_obj, editor):
        """Someone the file is shared with changed it: its owner hears of it."""
        owner = file_obj.owner
        if not can_access(owner, file_obj):
            return
        with translation.override(get_user_language(owner)):
            notify(
                recipient=owner,
                origin="files",
                title=_('%(actor)s edited "%(name)s"')
                % {"actor": editor.username, "name": file_obj.name},
                url=f"/files/{file_obj.parent_id}" if file_obj.parent_id else "/files",
                actor=editor,
                source=file_obj,
            )


@extend_schema(tags=["Files"])
class FileThumbnailView(NodeMixin, APIView):
    include_trashed = True

    @extend_schema(
        summary="Get the thumbnail of a file",
        description="A WebP picture of an image, a video or a document.",
        parameters=[ThumbnailQuerySerializer],
        responses={(200, "image/webp"): OpenApiTypes.BINARY, 304: None},
    )
    def get(self, request, uuid):
        query = ThumbnailQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        file_obj = self.node
        _require_file(file_obj)
        refuse_quarantined(file_obj)
        path = thumbnail_variant_path(file_obj.uuid, query.validated_data["size"])
        if path is None:
            raise NotFound(_("This file has no thumbnail."))

        # `private` so a shared proxy cannot hand one user's thumbnail to
        # another; the file's version changes whenever it is drawn again.
        cache_control = "private, max-age=86400, stale-while-revalidate=604800"
        unchanged = not_modified(request, file_obj, cache_control=cache_control)
        if unchanged:
            return unchanged
        response = FileResponse(
            default_storage.open(path, "rb"), content_type="image/webp"
        )
        response["ETag"] = file_etag(file_obj)
        response["Cache-Control"] = cache_control
        return response


@extend_schema(tags=["Files"])
class FileDownloadView(NodeMixin, APIView):
    @extend_schema(
        summary="Download a file, or a folder as an archive",
        description=(
            "A file as an attachment, an image as its rotation and crop show "
            "it. A folder as a ZIP of every file below it."
        ),
        responses={(200, "*/*"): OpenApiTypes.BINARY, 304: None},
    )
    def get(self, request, uuid):
        node = self.node
        if node.node_type == File.NodeType.SHORTCUT:
            raise ValidationError({"detail": _("A shortcut has no content.")})
        refuse_quarantined(node)

        if node.node_type == File.NodeType.FOLDER:
            response = StreamingHttpResponse(
                zip_stream(folder_entries(node)), content_type="application/zip"
            )
            response["Content-Disposition"] = (
                f'attachment; filename="{safe_filename(node.name)}.zip"'
            )
            return response

        # Its ETag would name the original bytes: the 304 below must not
        # answer for an edited image.
        if downloads_edited(node):
            response = edited_download_response(node)
            if response is not None:
                return response
        unchanged = not_modified(request, node)
        if unchanged:
            return unchanged
        if not node.content:
            raise NotFound(_("This file has no content."))
        redirect = signed_redirect(request, node, attachment=True)
        if redirect is not None:
            return redirect
        response = FileResponse(
            node.content.open("rb"),
            content_type=node.mime_type or "application/octet-stream",
            as_attachment=True,
            filename=node.name,
        )
        response["ETag"] = file_etag(node)
        response["Cache-Control"] = PRIVATE
        if node.size:
            FILES_DOWNLOAD_BYTES.inc(node.size)
        return response


@extend_schema(tags=["Files"])
class SelectionDownloadView(GenericAPIView):
    serializer_class = FileSelectionSerializer

    @extend_schema(
        summary="Download a selection as one archive",
        description=(
            "A ZIP of the files named and of everything below the folders "
            "named: one by one in `uuids`, or by `query`, a listing whose "
            "every node goes in. A file the malware policy blocks is left out."
        ),
        responses={(200, "application/zip"): OpenApiTypes.BINARY},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        if "query" in body.validated_data:
            nodes = queried_live_nodes(request, body.validated_data["query"])
        else:
            nodes = named_nodes(request.user, body.validated_data["uuids"])
        allowed = set(
            exclude_blocked(
                File.objects.filter(pk__in=[n.pk for n in nodes])
            ).values_list("pk", flat=True)
        )

        def entries():
            for node in nodes:
                if node.node_type == File.NodeType.FOLDER:
                    yield from folder_entries(node, prefix=f"{node.name}/")
                elif node.node_type == File.NodeType.FILE and node.pk in allowed:
                    yield node, node.name

        response = StreamingHttpResponse(
            zip_stream(entries()), content_type="application/zip"
        )
        response["Content-Disposition"] = 'attachment; filename="download.zip"'
        return response
