import uuid
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from knox.models import AuthToken
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.users.models import APITokenLabel
from workspace.users.services import api_tokens

User = get_user_model()

LIST_CREATE_URL = "/api/v1/auth/tokens"


def detail_url(token_uuid):
    return f"/api/v1/auth/tokens/{token_uuid}"


class APITokenTestMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            password="Str0ngP@ss!",
        )
        self.other = User.objects.create_user(username="bob", password="pass")
        self.client.force_authenticate(self.user)

    def _create_token(self, name="test", user=None, expires_at=None):
        """A token made the way the API makes one: its label and its value."""
        return api_tokens.create_token(
            user or self.user, name=name, expires_at=expires_at
        )


# ── List ────────────────────────────────────────────────────────


class ListTokensTests(APITokenTestMixin, APITestCase):
    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(LIST_CREATE_URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_empty_list(self):
        resp = self.client.get(LIST_CREATE_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])
        self.assertNotIn("X-Has-More", resp)

    def test_lists_own_tokens_newest_first(self):
        self._create_token(name="tok1")
        self._create_token(name="tok2")
        self._create_token(name="theirs", user=self.other)
        resp = self.client.get(LIST_CREATE_URL)
        self.assertEqual([t["name"] for t in resp.json()], ["tok2", "tok1"])

    def test_excludes_expired_tokens(self):
        self._create_token(name="active")
        label, _ = self._create_token(name="expired")
        AuthToken.objects.filter(pk=label.auth_token_id).update(
            expiry=timezone.now() - timedelta(hours=1)
        )

        resp = self.client.get(LIST_CREATE_URL)
        self.assertEqual([t["name"] for t in resp.json()], ["active"])
        self.assertEqual(self.client.get(detail_url(label.uuid)).status_code, 404)

    def test_a_token_is_named_by_its_uuid_and_shows_nothing_it_is_checked_against(
        self,
    ):
        label, raw = self._create_token(name="mytoken")
        resp = self.client.get(LIST_CREATE_URL)
        token = resp.json()[0]
        self.assertEqual(
            token,
            {
                "uuid": str(label.uuid),
                "name": "mytoken",
                "token_key": label.auth_token.token_key,
                "created_at": token["created_at"],
                "expires_at": None,
            },
        )
        self.assertTrue(token["created_at"].endswith("Z"))
        # token_key is a short prefix, much shorter than the full token
        self.assertLess(len(token["token_key"]), len(raw))
        self.assertNotIn(raw, resp.content.decode())
        self.assertNotIn(label.auth_token.digest, resp.content.decode())
        self.assertEqual(self.client.get(detail_url(label.uuid)).json(), token)


# ── Create ──────────────────────────────────────────────────────


class CreateTokenTests(APITokenTestMixin, APITestCase):
    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.post(LIST_CREATE_URL, {})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_create_minimal(self):
        resp = self.client.post(LIST_CREATE_URL, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        data = resp.json()
        label = APITokenLabel.objects.get()
        self.assertEqual(
            data,
            {
                "uuid": str(label.uuid),
                "name": "",
                "token_key": label.auth_token.token_key,
                "created_at": data["created_at"],
                "expires_at": None,
                "token": data["token"],
            },
        )
        self.assertTrue(data["token"].startswith(data["token_key"]))
        self.assertNotIn(label.auth_token.digest, resp.content.decode())

    def test_create_with_name(self):
        resp = self.client.post(
            LIST_CREATE_URL,
            {"name": "CI bot"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["name"], "CI bot")
        label = APITokenLabel.objects.get(uuid=resp.json()["uuid"])
        self.assertEqual(label.name, "CI bot")
        self.assertEqual(label.auth_token.user, self.user)

    def test_expires_at_is_stored_as_written(self):
        resp = self.client.post(
            LIST_CREATE_URL,
            {"expires_at": "2099-01-31T00:00:00Z"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["expires_at"], "2099-01-31T00:00:00Z")
        listed = self.client.get(LIST_CREATE_URL).json()
        self.assertEqual(listed[0]["expires_at"], "2099-01-31T00:00:00Z")

    def test_an_expiry_that_is_past_or_no_instant_is_refused_under_its_field(self):
        past = (timezone.now() - timedelta(minutes=1)).isoformat()
        for value in (past, "abc", 30):
            with self.subTest(value=value):
                resp = self.client.post(
                    LIST_CREATE_URL, {"expires_at": value}, format="json"
                )
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["expires_at"])
        self.assertFalse(AuthToken.objects.exists())

    def test_returned_token_authenticates(self):
        resp = self.client.post(
            LIST_CREATE_URL,
            {"name": "auth-test"},
            format="json",
        )
        raw_token = resp.json()["token"]

        # Use the token to call a protected endpoint
        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {raw_token}")
        me_resp = self.client.get("/api/v1/users/me")
        self.assertEqual(me_resp.status_code, 200)
        self.assertEqual(me_resp.json()["username"], "alice")


# ── Revoke ──────────────────────────────────────────────────────


class RevokeTokenTests(APITokenTestMixin, APITestCase):
    def test_unauthenticated_rejected(self):
        label, _ = self._create_token()
        self.client.force_authenticate(None)
        resp = self.client.delete(detail_url(label.uuid))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_revoke_own_token(self):
        label, _ = self._create_token()
        resp = self.client.delete(detail_url(label.uuid))
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.assertFalse(AuthToken.objects.filter(pk=label.auth_token_id).exists())
        self.assertFalse(APITokenLabel.objects.exists())

    def test_a_token_of_someone_else_answers_like_one_that_does_not_exist(self):
        theirs, _ = self._create_token(user=self.other)
        absent = uuid.uuid4()
        for method in ("get", "delete"):
            with self.subTest(method=method):
                send = getattr(self.client, method)
                hidden, missing = (
                    send(detail_url(theirs.uuid)),
                    send(detail_url(absent)),
                )
                self.assertEqual(hidden.status_code, 404)
                self.assertTrue(hidden.content)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (missing.status_code, missing.content),
                )
        self.assertTrue(AuthToken.objects.filter(pk=theirs.auth_token_id).exists())

    def test_revoked_token_no_longer_authenticates(self):
        label, raw = self._create_token()

        # Revoke
        self.client.delete(detail_url(label.uuid))

        # Try to use it
        self.client.force_authenticate(None)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {raw}")
        resp = self.client.get("/api/v1/users/me")
        self.assertIn(
            resp.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
        )


# ── Tokens made outside the API ─────────────────────────────────


class UnlabelledTokenTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")

    def test_the_migration_labels_the_tokens_that_have_none(self):
        migration = import_module(
            "workspace.users.migrations.0013_label_every_api_token"
        )
        bare, _ = AuthToken.objects.create(user=self.user)
        named, _ = api_tokens.create_token(self.user, name="kept")

        migration.label_every_token(apps, SimpleNamespace(connection=connection))

        self.assertEqual(APITokenLabel.objects.get(auth_token=bare).name, "")
        self.assertEqual(
            list(APITokenLabel.objects.filter(auth_token=named.auth_token)),
            [named],
        )

    def test_a_token_saved_in_the_admin_gets_its_label(self):
        staff = User.objects.create_superuser(username="root", password="pw")
        self.client.force_login(staff)
        resp = self.client.post(
            reverse("admin:knox_authtoken_add"), {"user": self.user.pk}
        )
        self.assertEqual(resp.status_code, 302, resp.content[:300])
        token = AuthToken.objects.get(user=self.user)
        self.assertEqual(APITokenLabel.objects.filter(auth_token=token).count(), 1)
