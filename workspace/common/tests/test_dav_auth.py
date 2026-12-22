import base64
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from knox.models import AuthToken

from workspace.common.dav import auth
from workspace.common.dav.auth import (
    authenticate_basic,
    clear_auth_cache,
)
from workspace.common.password_attempts import FROM_ONE_NETWORK, TooManyAttempts

User = get_user_model()
META = {"REMOTE_ADDR": "192.0.2.1"}


def _header(value):
    return "Basic " + base64.b64encode(value.encode()).decode()


class AuthenticateBasicTests(TestCase):
    def setUp(self):
        # The cache is module-global and keyed on what the client sends: without
        # a reset, a user cached by one test leaks into the next.
        clear_auth_cache()
        self.user = User.objects.create_user(
            username="davdc", email="dc@test.com", password="secret123"
        )

    def tearDown(self):
        clear_auth_cache()

    def test_valid_password(self):
        self.assertEqual(authenticate_basic("davdc", "secret123", META), self.user)

    def test_wrong_password_and_unknown_user(self):
        self.assertIsNone(authenticate_basic("davdc", "wrong", META))
        self.assertIsNone(authenticate_basic("nobody", "secret123", META))

    def test_inactive_user(self):
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(authenticate_basic("davdc", "secret123", META))

    def test_result_is_cached(self):
        """A second request with the same credentials must not re-run the
        (expensive) authentication backend within the cache TTL."""
        self.assertEqual(authenticate_basic("davdc", "secret123", META), self.user)
        with mock.patch("workspace.common.dav.auth.authenticate") as backend:
            self.assertEqual(authenticate_basic("davdc", "secret123", META), self.user)
        backend.assert_not_called()

    def test_expired_cache_entries_are_evicted(self):
        """The cache lives as long as the worker: an entry past its TTL must
        not stay in memory once another login is cached."""
        other = User.objects.create_user(username="davdc2", password="secret456")
        with mock.patch("workspace.common.dav.auth.time.monotonic", return_value=0):
            authenticate_basic("davdc", "secret123", META)
        later = auth.AUTH_TTL + 1
        with mock.patch("workspace.common.dav.auth.time.monotonic", return_value=later):
            authenticate_basic("davdc2", "secret456", META)
        self.assertEqual([user for user, _ in auth._auth_cache.values()], [other])

    def test_wrong_password_not_served_from_cache(self):
        """Caching a success must not let a wrong password through."""
        self.assertIsNotNone(authenticate_basic("davdc", "secret123", META))
        self.assertIsNone(authenticate_basic("davdc", "wrong", META))

    def test_too_many_wrong_passwords_refuse_the_right_one(self):
        for n in range(FROM_ONE_NETWORK):
            self.assertIsNone(authenticate_basic("davdc", f"wrong-{n}", META))

        with self.assertRaises(TooManyAttempts):
            authenticate_basic("davdc", "secret123", META)

    def test_an_api_token_still_works_then(self):
        _, token = AuthToken.objects.create(self.user)
        for n in range(FROM_ONE_NETWORK):
            authenticate_basic("davdc", f"wrong-{n}", META)

        self.assertEqual(authenticate_basic("davdc", token, META), self.user)

    def test_each_network_the_owner_syncs_from_stays_out_of_the_wider_limit(self):
        phone = {"REMOTE_ADDR": "198.51.100.1"}
        for meta in (META, phone):
            authenticate_basic("davdc", "secret123", meta)
        with mock.patch("workspace.common.password_attempts.FROM_ANYWHERE", 5):
            for n in range(5):
                meta = {"REMOTE_ADDR": f"203.0.113.{n}"}
                self.assertIsNone(authenticate_basic("davdc", f"wrong-{n}", meta))

            for meta in (META, phone):
                clear_auth_cache()
                with self.subTest(meta=meta):
                    self.assertEqual(
                        authenticate_basic("davdc", "secret123", meta), self.user
                    )

    def test_api_token_as_password(self):
        _, token = AuthToken.objects.create(self.user)
        self.assertEqual(authenticate_basic("davdc", token, META), self.user)

    def test_api_token_for_user_without_usable_password(self):
        # The OIDC scenario: no usable local password, a token is the only
        # credential such an account can present over Basic auth.
        sso_user = User.objects.create_user(username="ssodav", email="sso@test.com")
        self.assertFalse(sso_user.has_usable_password())
        _, token = AuthToken.objects.create(sso_user)
        self.assertEqual(authenticate_basic("ssodav", token, META), sso_user)

    def test_api_token_with_wrong_username(self):
        other = User.objects.create_user(
            username="otherdav", email="other@test.com", password="pw12345"
        )
        _, token = AuthToken.objects.create(other)
        self.assertIsNone(authenticate_basic("davdc", token, META))

    def test_expired_api_token(self):
        _, token = AuthToken.objects.create(self.user, timedelta(seconds=-1))
        self.assertIsNone(authenticate_basic("davdc", token, META))

    def test_revoked_api_token(self):
        instance, token = AuthToken.objects.create(self.user)
        instance.delete()
        self.assertIsNone(authenticate_basic("davdc", token, META))

    def test_api_token_inactive_user(self):
        _, token = AuthToken.objects.create(self.user)
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(authenticate_basic("davdc", token, META))
