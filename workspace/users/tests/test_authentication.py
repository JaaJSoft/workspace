import base64

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone
from knox.models import AuthToken
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.users.services.settings import set_setting

User = get_user_model()


class ActiveZoneView(APIView):
    def get(self, request):
        return Response({"zone": timezone.get_current_timezone_name()})


urlpatterns = [path("api/v1/active-zone", ActiveZoneView.as_view())]


@override_settings(ROOT_URLCONF=__name__)
class ApiCredentialsRunInTheUserZoneTests(TestCase):
    """The session middleware cannot see a user that DRF authenticates from
    a header, so a script calling with a token or a password must still get
    its owner's zone, as the same call from the browser does."""

    def setUp(self):
        self.user = User.objects.create_user(username="tokyo", password="pass")
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")

    def tearDown(self):
        cache.clear()
        timezone.deactivate()

    def zone(self, **headers):
        resp = self.client.get("/api/v1/active-zone", **headers)
        self.assertEqual(resp.status_code, 200)
        return resp.json()["zone"]

    def test_a_session_runs_in_the_user_zone(self):
        self.client.force_login(self.user)
        self.assertEqual(self.zone(), "Asia/Tokyo")

    def test_a_token_runs_in_the_user_zone(self):
        _, token = AuthToken.objects.create(self.user)
        self.assertEqual(self.zone(HTTP_AUTHORIZATION=f"Token {token}"), "Asia/Tokyo")

    def test_a_password_runs_in_the_user_zone(self):
        credentials = base64.b64encode(b"tokyo:pass").decode()
        self.assertEqual(
            self.zone(HTTP_AUTHORIZATION=f"Basic {credentials}"), "Asia/Tokyo"
        )

    def test_the_zone_does_not_outlive_the_request(self):
        _, token = AuthToken.objects.create(self.user)
        self.zone(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(timezone.get_current_timezone_name(), "UTC")
