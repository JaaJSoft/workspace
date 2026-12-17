from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.http import HttpResponse
from django.utils import timezone, translation

from workspace.common.prefetch import is_speculative
from workspace.users.services import presence as presence_service
from workspace.users.services.settings import (
    get_user_language,
    get_user_timezone,
    read_once,
)


class SettingsReadOnceMiddleware:
    """Read each module of user settings once per request.

    Above every reader of a setting: the timezone and language middlewares,
    the context processors, the view. A streaming body runs after this
    returns, so a stream open for minutes reads changes as they happen.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with read_once():
            return self.get_response(request)


class AjaxLoginRedirectMiddleware:
    """Return 401 instead of 302-to-login for AJAX/async requests.

    When a session expires, Django's @login_required returns a 302 redirect
    to the login page.  For normal page loads this is fine, but for AJAX
    requests (alpine-ajax, fetch, XHR) the browser silently follows the
    redirect and injects the login page HTML into the partial container.

    This middleware intercepts those redirects and returns a 401 so the
    frontend can detect it and redirect the whole page.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            response.status_code == 302
            and response.get("Location", "").startswith(settings.LOGIN_URL)
            and self._is_ajax(request)
        ):
            return HttpResponse("login_required", status=401)
        return response

    @staticmethod
    def _is_ajax(request):
        return (
            request.headers.get("X-Alpine-Request")
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        )


class TimezoneMiddleware:
    """Activate the user's configured timezone for the duration of the request.

    Everything downstream (|date / |timesince filters, localtime(),
    localdate(), __date ORM lookups) then resolves in that zone. The
    finally-deactivate keeps the zone from leaking to the next request
    served by the same worker thread. Streaming/SSE generators run after
    the deactivate and therefore stay in UTC - they only emit ISO strings.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if hasattr(request, "user") and request.user.is_authenticated:
            timezone.activate(get_user_timezone(request.user))
        else:
            timezone.deactivate()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()


class LanguageMiddleware:
    """Activate the user's interface language for the duration of the request.

    The language is the user's stored choice, never the browser's
    Accept-Language: the language picker in Settings is the only way in, so a
    French browser does not get Django's own French strings (dates, form and
    API errors) in the middle of a page whose text is still English. Anonymous
    pages render in LANGUAGE_CODE. Deactivated in the finally for the same
    reason as TimezoneMiddleware, and streaming bodies run in LANGUAGE_CODE.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if hasattr(request, "user") and request.user.is_authenticated:
            translation.activate(get_user_language(request.user))
        else:
            translation.activate(settings.LANGUAGE_CODE)
        request.LANGUAGE_CODE = translation.get_language()
        try:
            response = self.get_response(request)
        finally:
            translation.deactivate()
        response.headers.setdefault("Content-Language", request.LANGUAGE_CODE)
        return response


# What a page asks for itself (a fetch, ``empty``) and what someone opens
# (``document``). The rest the browser loads on its own: the images of a
# message that arrived in a tab nobody looks at, the service worker and the
# manifest of the installed app. A client that sends no Sec-Fetch-Dest (an
# older browser) is counted.
_PRESENCE_DESTINATIONS = {"", "document", "empty"}


def _from_browser_session(request):
    """Whether the request is the browser session of its user, not a client
    holding a credential of its own: a script's API token, the password a
    calendar or contacts app syncs with."""
    session = getattr(request, "session", None)
    return session is not None and session.get(SESSION_KEY) == str(request.user.pk)


class PresenceMiddleware:
    """Update user presence on every request a person makes in the browser.

    Skipped for SSE streams and for requests the page flags as sent while
    nobody was in front of it (``page_attention.js``): a tab left open keeps
    refreshing on its own, and counting that as activity would hold back web
    push on the user's other devices. The page can only flag what it fetches,
    so what the browser loads by itself is skipped by its Sec-Fetch-Dest.
    Skipped for a prefetch too: the browser may send one for a page nobody
    opens. And for API tokens and DAV clients, which sync while their owner
    is away.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            hasattr(request, "user")
            and request.user.is_authenticated
            and not getattr(request, "_is_sse_stream", False)
            and not request.headers.get("X-Page-Unattended")
            and request.headers.get("Sec-Fetch-Dest", "") in _PRESENCE_DESTINATIONS
            and not is_speculative(request)
            and _from_browser_session(request)
        ):
            presence_service.touch(request.user.id)
        return response
