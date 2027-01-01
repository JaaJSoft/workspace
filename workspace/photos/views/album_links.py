"""Public endpoints of album links: no account, the token is the credential.

A token reaches the items of its album that the album shows through links
(``queries.link_files``), nothing else: any other file is a 404, whatever
uuid the request names. A password-protected link also wants the access
cookie ``verify`` hands out.
"""

from django.contrib.auth.hashers import check_password
from django.http import Http404
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from workspace.common.exceptions import Gone
from workspace.common.link_access import keep_private
from workspace.core.module_guard import ModuleVisible
from workspace.files.serializers import ThumbnailQuerySerializer
from workspace.files.views.share_links import ShareLinkVerifyThrottle

from ..queries import link_files
from ..serializers import AlbumLinkVerifySerializer
from ..services.album_links import find_link, grant_access, has_access
from .album_files import (
    archive_response,
    content_response,
    rendition_response,
    thumbnail_response,
)

_BYTES = {200: OpenApiResponse(description="The bytes.")}


class _PublicView(GenericAPIView):
    # No authentication, so ModuleVisible lets every visitor through; it is
    # kept so a signed-in caller meets the same module guard as everywhere else.
    permission_classes = [ModuleVisible, AllowAny]
    authentication_classes = []

    def live_link(self):
        """The link of the URL: a 404 for none, a 410 past its expiry."""
        link = find_link(self.kwargs["token"])
        if link is None:
            raise Http404
        if link.is_expired:
            raise Gone(_("This link has expired."))
        return link

    def open_link(self):
        """The link, once the request may read it."""
        link = self.live_link()
        if not has_access(link, self.request):
            raise PermissionDenied(_("Password required."))
        self.request.unlocked_by_cookie = link.has_password
        return link

    def link_file(self):
        """``(link, file)`` for the item of the URL, when the link shows it."""
        link = self.open_link()
        files = link_files(link.album).select_related("media_item")
        file_obj = files.filter(pk=self.kwargs["uuid"]).first()
        if file_obj is None:
            raise Http404
        return link, file_obj

    def require_downloads(self, link):
        if not link.allow_download:
            raise PermissionDenied(_("This link does not allow downloads."))

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if getattr(request, "unlocked_by_cookie", False):
            keep_private(response)
        return response


@extend_schema(tags=["Photos - Album links"])
class AlbumLinkVerifyView(_PublicView):
    serializer_class = AlbumLinkVerifySerializer
    throttle_classes = [ShareLinkVerifyThrottle]

    @extend_schema(
        summary="Unlock a password-protected album link",
        description=(
            "Sets the cookie that unlocks the link for an hour. "
            "Five wrong passwords a minute for a link."
        ),
        responses={204: None},
    )
    def post(self, request, *args, **kwargs):
        link = self.live_link()
        if not link.has_password:
            raise ValidationError({"detail": _("This link has no password.")})
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        if not check_password(body.validated_data["password"], link.password):
            raise PermissionDenied(_("Invalid password."))
        ShareLinkVerifyThrottle().forgive(request, self)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        grant_access(response, request, link)
        return response


@extend_schema(tags=["Photos - Album links"])
class AlbumLinkThumbnailView(_PublicView):
    @extend_schema(
        summary="Thumbnail of a photo of a linked album",
        parameters=[ThumbnailQuerySerializer],
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        _link, file_obj = self.link_file()
        # `public`: the token is the only credential and already in the URL
        # a cache would key on, as for file links.
        return thumbnail_response(
            request, file_obj, cache_control="public, max-age=3600"
        )


@extend_schema(tags=["Photos - Album links"])
class AlbumLinkContentView(_PublicView):
    @extend_schema(
        summary="A photo or a video of a linked album, inline",
        description=(
            "The original when the link allows downloads, otherwise a "
            "rendition without metadata."
        ),
        responses=_BYTES,
    )
    def get(self, request, *args, **kwargs):
        link, file_obj = self.link_file()
        if not link.allow_download:
            return rendition_response(request, file_obj)
        return content_response(request, file_obj)


@extend_schema(tags=["Photos - Album links"])
class AlbumLinkDownloadView(_PublicView):
    @extend_schema(
        summary="Download a photo or a video of a linked album", responses=_BYTES
    )
    def get(self, request, *args, **kwargs):
        link, file_obj = self.link_file()
        self.require_downloads(link)
        return content_response(request, file_obj, attachment=True)


@extend_schema(tags=["Photos - Album links"])
class AlbumLinkArchiveView(_PublicView):
    @extend_schema(summary="Download a linked album as a zip", responses=_BYTES)
    def get(self, request, *args, **kwargs):
        link = self.open_link()
        self.require_downloads(link)
        return archive_response(link_files(link.album), link.album.title)
