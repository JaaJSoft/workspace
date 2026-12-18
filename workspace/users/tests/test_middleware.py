from unittest.mock import patch

from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseRedirect, StreamingHttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone as dj_timezone
from django.utils import translation

from workspace.users.middleware import (
    AjaxLoginRedirectMiddleware,
    LanguageMiddleware,
    PresenceMiddleware,
    SettingsReadOnceMiddleware,
    TimezoneMiddleware,
)
from workspace.users.services import settings as settings_service
from workspace.users.services.settings import get_setting, set_setting

User = get_user_model()


# ── AjaxLoginRedirectMiddleware ─────────────────────────────────


class AjaxLoginRedirectMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def _get_middleware(self, response):
        return AjaxLoginRedirectMiddleware(lambda request: response)

    @override_settings(LOGIN_URL="/accounts/login/")
    def test_ajax_redirect_to_login_returns_401(self):
        response = HttpResponseRedirect("/accounts/login/?next=/dashboard")
        middleware = self._get_middleware(response)
        request = self.factory.get("/dashboard", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        result = middleware(request)
        self.assertEqual(result.status_code, 401)

    @override_settings(LOGIN_URL="/accounts/login/")
    def test_alpine_request_redirect_to_login_returns_401(self):
        response = HttpResponseRedirect("/accounts/login/?next=/dashboard")
        middleware = self._get_middleware(response)
        request = self.factory.get("/dashboard", HTTP_X_ALPINE_REQUEST="true")
        result = middleware(request)
        self.assertEqual(result.status_code, 401)

    @override_settings(LOGIN_URL="/accounts/login/")
    def test_non_ajax_redirect_passes_through(self):
        response = HttpResponseRedirect("/accounts/login/?next=/dashboard")
        middleware = self._get_middleware(response)
        request = self.factory.get("/dashboard")
        result = middleware(request)
        self.assertEqual(result.status_code, 302)

    @override_settings(LOGIN_URL="/accounts/login/")
    def test_non_login_redirect_passes_through(self):
        response = HttpResponseRedirect("/somewhere-else/")
        middleware = self._get_middleware(response)
        request = self.factory.get("/page", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        result = middleware(request)
        self.assertEqual(result.status_code, 302)

    @override_settings(LOGIN_URL="/accounts/login/")
    def test_non_redirect_passes_through(self):
        response = HttpResponse("OK", status=200)
        middleware = self._get_middleware(response)
        request = self.factory.get("/page", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        result = middleware(request)
        self.assertEqual(result.status_code, 200)


# ── PresenceMiddleware ──────────────────────────────────────────


class PresenceMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="alice", password="pass")

    def _get_middleware(self):
        return PresenceMiddleware(lambda request: HttpResponse("OK"))

    def _request(self, **headers):
        """A request of *self.user*'s browser session."""
        request = self.factory.get("/page", **headers)
        request.user = self.user
        request.session = {SESSION_KEY: str(self.user.pk)}
        return request

    @patch("workspace.users.middleware.presence_service")
    def test_touches_authenticated_user(self, mock_ps):
        self._get_middleware()(self._request())
        mock_ps.touch.assert_called_once_with(self.user.id)

    @patch("workspace.users.middleware.presence_service")
    def test_touches_for_a_fetch_and_a_navigation(self, mock_ps):
        for destination in ("empty", "document"):
            with self.subTest(destination=destination):
                mock_ps.reset_mock()
                self._get_middleware()(self._request(HTTP_SEC_FETCH_DEST=destination))
                mock_ps.touch.assert_called_once_with(self.user.id)

    @patch("workspace.users.middleware.presence_service")
    def test_skips_anonymous_user(self, mock_ps):
        middleware = self._get_middleware()
        request = self.factory.get("/page")
        request.user = AnonymousUser()
        request.session = {}
        middleware(request)
        mock_ps.touch.assert_not_called()

    @patch("workspace.users.middleware.presence_service")
    def test_skips_sse_stream(self, mock_ps):
        request = self._request()
        request._is_sse_stream = True
        self._get_middleware()(request)
        mock_ps.touch.assert_not_called()

    @patch("workspace.users.middleware.presence_service")
    def test_skips_request_sent_from_unattended_page(self, mock_ps):
        # A tab left open refreshes on its own; that is not the user being
        # active, and counting it would hold back push on their other devices.
        self._get_middleware()(self._request(HTTP_X_PAGE_UNATTENDED="1"))
        mock_ps.touch.assert_not_called()

    @patch("workspace.users.middleware.presence_service")
    def test_skips_what_the_browser_loads_by_itself(self, mock_ps):
        # The page cannot flag an image it renders: a message arriving in a
        # tab nobody looks at would bring its reader back online.
        for destination in ("image", "video", "manifest", "serviceworker", "iframe"):
            with self.subTest(destination=destination):
                self._get_middleware()(self._request(HTTP_SEC_FETCH_DEST=destination))
                mock_ps.touch.assert_not_called()

    @patch("workspace.users.middleware.presence_service")
    def test_skips_a_user_authenticated_by_a_credential_of_their_own(self, mock_ps):
        # An API token or a DAV password: a script or a sync, not the person.
        request = self.factory.get("/page")
        request.user = self.user
        request.session = {}
        self._get_middleware()(request)
        mock_ps.touch.assert_not_called()

    @patch("workspace.users.middleware.presence_service")
    def test_skips_when_no_user_attr(self, mock_ps):
        middleware = self._get_middleware()
        request = self.factory.get("/page")
        # request has no 'user' attribute (raw request)
        if hasattr(request, "user"):
            delattr(request, "user")
        middleware(request)
        mock_ps.touch.assert_not_called()


# ── TimezoneMiddleware ──────────────────────────────────────────


class TimezoneMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="tzuser", password="pass")

    def tearDown(self):
        cache.clear()
        dj_timezone.deactivate()

    def _run(self, request):
        seen = {}

        def view(_request):
            seen["tz"] = dj_timezone.get_current_timezone_name()
            return HttpResponse("ok")

        TimezoneMiddleware(view)(request)
        return seen["tz"]

    def test_activates_stored_timezone(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        request = self.factory.get("/")
        request.user = self.user
        self.assertEqual(self._run(request), "Europe/Paris")

    def test_anonymous_request_stays_utc(self):
        request = self.factory.get("/")
        request.user = AnonymousUser()
        self.assertEqual(self._run(request), "UTC")

    def test_invalid_stored_timezone_falls_back_to_utc(self):
        set_setting(self.user, "core", "timezone", "Mars/Olympus")
        request = self.factory.get("/")
        request.user = self.user
        self.assertEqual(self._run(request), "UTC")

    def test_deactivates_after_response(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        request = self.factory.get("/")
        request.user = self.user
        self._run(request)
        self.assertEqual(dj_timezone.get_current_timezone_name(), "UTC")

    def test_registered_in_middleware_stack(self):
        from django.conf import settings as dj_settings

        self.assertIn(
            "workspace.users.middleware.TimezoneMiddleware", dj_settings.MIDDLEWARE
        )


# ── LanguageMiddleware ──────────────────────────────────────────


class LanguageMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="languser", password="pass")

    def tearDown(self):
        cache.clear()
        translation.deactivate()

    def _run(self, request):
        seen = {}

        def view(_request):
            seen["language"] = translation.get_language()
            seen["settings_title"] = translation.gettext("Settings")
            return HttpResponse("ok")

        response = LanguageMiddleware(view)(request)
        return seen, response

    def test_activates_stored_language(self):
        set_setting(self.user, "core", "language", "fr")
        request = self.factory.get("/")
        request.user = self.user
        seen, response = self._run(request)
        self.assertEqual(seen["language"], "fr")
        self.assertEqual(seen["settings_title"], "Paramètres")
        self.assertEqual(request.LANGUAGE_CODE, "fr")
        self.assertEqual(response["Content-Language"], "fr")

    def test_user_without_a_choice_gets_the_default_language(self):
        request = self.factory.get("/", HTTP_ACCEPT_LANGUAGE="fr-FR,fr;q=0.9")
        request.user = self.user
        seen, response = self._run(request)
        self.assertEqual(seen["language"], "en")
        self.assertEqual(response["Content-Language"], "en")

    def test_anonymous_request_ignores_accept_language(self):
        request = self.factory.get("/", HTTP_ACCEPT_LANGUAGE="fr-FR,fr;q=0.9")
        request.user = AnonymousUser()
        seen, _response = self._run(request)
        self.assertEqual(seen["language"], "en")
        self.assertEqual(seen["settings_title"], "Settings")

    def test_unsupported_stored_language_falls_back_to_default(self):
        set_setting(self.user, "core", "language", "xx")
        request = self.factory.get("/")
        request.user = self.user
        seen, _response = self._run(request)
        self.assertEqual(seen["language"], "en")

    def test_deactivates_after_response(self):
        set_setting(self.user, "core", "language", "fr")
        request = self.factory.get("/")
        request.user = self.user
        self._run(request)
        self.assertEqual(translation.get_language(), "en")

    def test_stored_language_renders_the_settings_page_in_it(self):
        set_setting(self.user, "core", "language", "fr")
        self.client.force_login(self.user)
        response = self.client.get("/users/settings")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<html\n  lang="fr"')
        self.assertContains(response, "Langue et région")
        self.assertContains(response, 'src="/i18n/fr?v=')


# ── SettingsReadOnceMiddleware ──────────────────────────────────


class SettingsReadOnceMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="reader", password="pass")
        set_setting(self.user, "core", "theme", "light")
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _counting_reads(self):
        return patch.object(
            settings_service,
            "_cached_module_settings",
            wraps=settings_service._cached_module_settings,
        )

    def test_the_view_reads_a_module_once(self):
        def view(_request):
            get_setting(self.user, "core", "theme")
            get_setting(self.user, "core", "timezone")
            return HttpResponse("ok")

        with self._counting_reads() as reads:
            SettingsReadOnceMiddleware(view)(self.factory.get("/"))
        self.assertEqual(reads.call_count, 1)

    def test_a_streaming_body_reads_every_time(self):
        """A stream stays open for minutes: it must see a setting changed in
        another process meanwhile."""

        def body():
            yield get_setting(self.user, "core", "theme")
            yield get_setting(self.user, "core", "theme")

        def view(_request):
            get_setting(self.user, "core", "theme")
            return StreamingHttpResponse(body())

        with self._counting_reads() as reads:
            response = SettingsReadOnceMiddleware(view)(self.factory.get("/"))
            b"".join(response.streaming_content)
        self.assertEqual(reads.call_count, 3)

    def test_runs_above_every_middleware_reading_a_setting(self):
        from django.conf import settings as dj_settings

        stack = dj_settings.MIDDLEWARE
        scope = stack.index("workspace.users.middleware.SettingsReadOnceMiddleware")
        for reader in ("TimezoneMiddleware", "LanguageMiddleware"):
            self.assertLess(scope, stack.index(f"workspace.users.middleware.{reader}"))


class SettingsReadOnceRequestTests(TestCase):
    """Through the whole stack, as a browser reaches it."""

    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="pass")
        set_setting(self.user, "core", "theme", "light")
        self.client.force_login(self.user)
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_a_page_reads_each_module_once(self):
        with patch.object(
            settings_service,
            "_cached_module_settings",
            wraps=settings_service._cached_module_settings,
        ) as reads:
            response = self.client.get("/users/settings")
        self.assertEqual(response.status_code, 200)
        modules = [call.args[1] for call in reads.call_args_list]
        self.assertIn("core", modules)
        self.assertEqual(len(modules), len(set(modules)), modules)

    def test_a_bulk_write_answers_what_it_stored(self):
        """The timezone and language middlewares read the module before the
        view writes to it."""
        response = self.client.patch(
            "/api/v1/settings/core",
            {"theme": "dark"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["theme"], "dark")
