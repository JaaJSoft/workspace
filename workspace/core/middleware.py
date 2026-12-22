"""HTTP middleware that knows the app's URLs."""

from django.http import JsonResponse
from django.utils.cache import patch_vary_headers

API_PREFIX = "/api/"


class ApiFragmentGateMiddleware:
    """Refuse the API to a request alpine-ajax makes.

    alpine-ajax merges the answer into the page as markup, whatever its
    ``Content-Type``, and the API hands out bytes other people wrote: the
    content of a shared file, an attachment, the subject of a mail in a JSON
    list. No page swaps from the API, so a request that does was sent there by
    a crafted link. Judged here, on the path Django routes: the browser would
    have to guess what an encoded path turns into.

    The ``Vary`` keeps an answer the browser stored for something else (an
    image, a preview) from being handed to such a request without asking.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path_info.startswith(API_PREFIX):
            return self.get_response(request)
        if request.headers.get("X-Alpine-Request"):
            response = JsonResponse(
                {"detail": "The API does not serve page fragments."}, status=400
            )
        else:
            response = self.get_response(request)
        patch_vary_headers(response, ["X-Alpine-Request"])
        return response
