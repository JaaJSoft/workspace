"""Project-wide HTTP middleware."""

from hashlib import md5

from django.middleware.csrf import get_token
from django.middleware.http import (
    ConditionalGetMiddleware as DjangoConditionalGetMiddleware,
)
from django.utils.cache import patch_vary_headers
from django.utils.http import quote_etag

from .pagination import HAS_MORE_HEADER, TOTAL_COUNT_HEADER
from .prefetch import is_prefetchable, refused_speculation, speculative_purpose

# What a list page says outside its body. A 304 carries none of them, so the
# client keeps the values it stored with the body.
PAGE_HEADERS = (HAS_MORE_HEADER, TOTAL_COUNT_HEADER)


class ConditionalGetMiddleware(DjangoConditionalGetMiddleware):
    """Django's conditional GET, with a weak ETag that covers a list page's headers.

    The tag is weak from the start: the compression middleware, further out,
    weakens the tag of a 200 it compresses and leaves a 304 alone, and a 304
    must carry the tag its 200 would (RFC 9110 section 15.4.5). Django hashes
    the body alone, so a page whose rows stayed while its total or its next
    page changed would match, and the client would go on reading the total
    it stored: the tag covers those headers too.
    """

    def process_response(self, request, response):
        if (
            request.method == "GET"
            and not response.has_header("ETag")
            and not response.streaming
            and response.content
            and self.needs_etag(response)
        ):
            digest = md5(response.content, usedforsecurity=False)
            for name in PAGE_HEADERS:
                if response.has_header(name):
                    digest.update(f"\n{name}: {response[name]}".encode())
            response.headers["ETag"] = "W/" + quote_etag(digest.hexdigest())
        return super().process_response(request, response)


class CacheControlMiddleware:
    """Set ``Cache-Control: private, no-cache`` on every response that names no
    policy, and ``Vary: X-Alpine-Request`` on HTML ones.

    Without an explicit policy, freshness is left to per-browser heuristics
    (RFC 9111 section 4.2.2), and nothing keeps a shared cache from storing
    one user's answer: a page, a JSON list, a download. ``private`` keeps it
    to that user's browser; ``no-cache`` means "store, but revalidate before
    reuse", so a repeat request hits the ETag path and costs a 304. Never
    use ``no-store`` here: it disables the bfcache and makes
    ConditionalGetMiddleware skip the ETag entirely.

    A page and the fragment alpine-ajax swaps into it often share a URL. Back
    and forward reuse the stored response without revalidating it, ``no-cache``
    or not, unless its ``Vary`` headers no longer match: without the ``Vary``,
    going back to a page whose last fetch was a swap shows the bare fragment.

    Responses that already declare a policy (thumbnails, SSE, the API's
    CacheControlMixin) keep it. Static files never get here: WhiteNoise
    answers them further out.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.get("Content-Type", "").startswith("text/html"):
            patch_vary_headers(response, ["X-Alpine-Request"])
        if not response.get("Cache-Control"):
            response["Cache-Control"] = "private, no-cache"
        return response


class CsrfCookieMiddleware:
    """Set the CSRF cookie on every HTML page a signed-in user gets.

    No page of the shell renders the token: Django masks it afresh on each
    render, so a page carrying it is never the same twice and never
    revalidates to a 304. Its scripts read the token from the cookie instead
    (``getCSRFToken``), so every page sets the cookie, however the session
    was signed in. Below CsrfViewMiddleware, which writes the cookie on the
    way out once ``get_token`` asked for it.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        is_page = response.get("Content-Type", "").startswith("text/html")
        if is_page and request.user.is_authenticated:
            get_token(request)
        return response


class PrefetchGateMiddleware:
    """Refuse a speculative request for a view that did not opt in.

    A prefetch (``Sec-Purpose: prefetch``) runs the view before anyone decided
    to open the page, so only views marked ``@prefetchable`` answer it. A
    prerender also runs the page's scripts, which no view vouches for: it is
    always refused.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        purpose = speculative_purpose(request)
        if purpose is None:
            return None
        if "prerender" in purpose or not is_prefetchable(view_func):
            return refused_speculation()
        return None
