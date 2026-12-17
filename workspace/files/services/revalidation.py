"""Answering a browser that already holds what it asks for again."""

from django.http import HttpResponseNotModified
from django.utils.cache import parse_etags

# A file's bytes may change under the same URL: a browser keeps them and asks
# whether they did before reusing them.
PRIVATE = "private, no-cache"


def file_etag(file_obj, variant=""):
    """The quoted ``ETag`` of *file_obj*'s current version, or of *variant*
    of it (a rendition) when named."""
    tag = file_obj.version_tag()
    return f'"{tag}-{variant}"' if variant else f'"{tag}"'


def not_modified(request, etag, *, cache_control=PRIVATE):
    """A 304 when the client already holds *etag*, else None.

    Asked before a blob is opened. The comparison is weak (RFC 9110 section
    13.1.2): the compression middleware hands a compressed body out under
    ``W/`` and the tag, and the browser sends it back as it got it. ``*`` is
    left to the middleware, which only answers it for a response that exists:
    a row can stand before its bytes do (a WebDAV upload in progress).
    """
    held = parse_etags(request.META.get("HTTP_IF_NONE_MATCH", ""))
    matched = next((tag for tag in held if tag.removeprefix("W/") == etag), None)
    if matched is None:
        return None
    # No Content-Type: a cache lays the 304's headers over the stored response.
    response = HttpResponseNotModified()
    # The tag in the form the client holds: what its 200 carried, weakened if
    # the compression middleware sent it compressed, which the 304 must repeat.
    response["ETag"] = matched
    response["Cache-Control"] = cache_control
    return response
