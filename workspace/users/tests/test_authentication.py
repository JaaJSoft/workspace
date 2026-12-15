import base64

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone, translation
from knox.models import AuthToken
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.users.services.settings import set_setting

User = get_user_model()


class ActiveLocaleView(APIView):
    def get(self, request):
        return Response(
            {
                "zone": timezone.get_current_timezone_name(),
                "language": translation.get_language(),
            }
        )


class MissingView(APIView):
    def get(self, request):
        raise NotFound


urlpatterns = [
    path("api/v1/active-locale", ActiveLocaleView.as_view()),
    path("api/v1/missing", MissingView.as_view()),
]


@override_settings(ROOT_URLCONF=__name__)
class ApiCredentialsRunInTheUserLocaleTests(TestCase):
    """The session middlewares cannot see a user that DRF authenticates from
    a header, so a script calling with a token must still get its owner's
    zone and language, as the same call from the browser does."""

    EXPECTED = {"zone": "Asia/Tokyo", "language": "fr"}

    def setUp(self):
        self.user = User.objects.create_user(username="tokyo", password="pass")
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        set_setting(self.user, "core", "language", "fr")

    def tearDown(self):
        cache.clear()
        timezone.deactivate()
        translation.deactivate()

    def locale(self, **headers):
        resp = self.client.get("/api/v1/active-locale", **headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["Content-Language"], "fr")
        return resp.json()

    def token(self):
        _, token = AuthToken.objects.create(self.user)
        return {"HTTP_AUTHORIZATION": f"Token {token}"}

    def test_a_session_runs_in_the_user_locale(self):
        self.client.force_login(self.user)
        self.assertEqual(self.locale(), self.EXPECTED)

    def test_a_token_runs_in_the_user_locale(self):
        self.assertEqual(self.locale(**self.token()), self.EXPECTED)

    def test_an_error_reads_in_the_user_language(self):
        resp = self.client.get("/api/v1/missing", **self.token())
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json(), {"detail": "Non trouvé."})

    def test_the_locale_does_not_outlive_the_request(self):
        self.locale(**self.token())
        self.assertEqual(timezone.get_current_timezone_name(), "UTC")
        self.assertEqual(translation.get_language(), settings.LANGUAGE_CODE)


@override_settings(ROOT_URLCONF=__name__)
class ApiRefusesAPasswordTests(TestCase):
    """The API takes a session or a token, never the account password: a
    password check costs a full PBKDF2 derivation, paid again on every call.
    """

    def test_a_password_is_answered_like_no_credentials(self):
        User.objects.create_user(username="script", password="pass")
        credentials = base64.b64encode(b"script:pass").decode()

        with_password = self.client.get(
            "/api/v1/active-locale", HTTP_AUTHORIZATION=f"Basic {credentials}"
        )
        anonymous = self.client.get("/api/v1/active-locale")

        self.assertEqual(
            (with_password.status_code, with_password.content),
            (anonymous.status_code, anonymous.content),
        )
