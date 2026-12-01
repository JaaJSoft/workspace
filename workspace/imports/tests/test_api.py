import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from workspace.imports.models import ImportConnection, ImportJob
from workspace.imports.services import connections as svc

from .fakes import fake_provider

User = get_user_model()

BASE = "/api/v1/imports"


@override_settings(IMPORTS_ALLOWED_HOSTS=["cloud.example.org"])
class ImportsApiTestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw")
        self.other = User.objects.create_user(username="bob", password="pw")
        self.provider = fake_provider()
        self.client.force_authenticate(self.user)

    def connection(self, owner=None, name="mine"):
        return svc.create_connection(
            owner or self.user,
            provider="fake",
            name=name,
            base_url="https://cloud.example.org",
            username="a",
            secret="good",
        )

    def assertAnswersLikeAbsent(self, method, hidden, absent, **kwargs):
        """A row out of reach and one that does not exist: the same answer,
        byte for byte."""
        send = getattr(self.client, method)
        answer, missing = send(hidden, **kwargs), send(absent, **kwargs)
        self.assertEqual(
            (answer.status_code, answer.content), (missing.status_code, missing.content)
        )
        return answer


class ProvidersApiTests(ImportsApiTestCase):
    def test_providers_lists_available_ones(self):
        response = self.client.get(f"{BASE}/providers")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-Has-More", response)
        slugs = {p["slug"] for p in response.json()}
        self.assertLessEqual({"webdav", "nextcloud", "fake"}, slugs)
        fake = next(p for p in response.json() if p["slug"] == "fake")
        self.assertEqual(
            fake,
            {
                "slug": "fake",
                "name": "Fake cloud",
                "auth": "credentials",
                "has_login_flow": True,
                "types": ["contacts", "files"],
            },
        )

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"{BASE}/providers").status_code, 403)
        self.assertEqual(self.client.get(f"{BASE}/connections").status_code, 403)


class ConnectionsApiTests(ImportsApiTestCase):
    def _create(self, **overrides):
        payload = {
            "provider": "fake",
            "name": "My cloud",
            "base_url": "https://cloud.example.org",
            "username": "alice",
            "secret": "good",
        }
        payload.update(overrides)
        return self.client.post(f"{BASE}/connections", payload, format="json")

    # create

    def test_create_returns_the_connection_without_its_secret(self):
        response = self._create()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        created = ImportConnection.objects.get()
        self.assertEqual(
            data,
            {
                "uuid": str(created.uuid),
                "provider": {"slug": "fake", "name": "Fake cloud"},
                "name": "My cloud",
                "base_url": "https://cloud.example.org/dav",
                "username": "alice",
                "has_secret": True,
                "capabilities": {
                    "types": ["files"],
                    "quota_used": 42,
                    "quota_available": None,
                    "server_version": "",
                    "apps": [],
                },
                "last_checked_at": data["last_checked_at"],
                "last_error": "",
                "created_at": data["created_at"],
                "updated_at": data["updated_at"],
            },
        )
        self.assertTrue(data["created_at"].endswith("Z"))
        self.assertEqual(
            self.client.get(f"{BASE}/connections/{created.uuid}").json(), data
        )

    def test_create_with_bad_credentials_is_a_400_with_the_remote_message(self):
        response = self._create(secret="wrong")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "bad secret"})
        self.assertFalse(ImportConnection.objects.exists())

    def test_create_with_unknown_provider_is_a_400(self):
        response = self._create(provider="dropbox")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["provider"])

    @override_settings(IMPORTS_ALLOWED_HOSTS=[])
    def test_create_with_unsafe_url_is_a_400(self):
        response = self._create(base_url="http://169.254.169.254/latest")
        self.assertEqual(response.status_code, 400)
        self.assertIn("will not contact", response.json()["detail"])

    def test_create_validates_the_payload(self):
        response = self._create(base_url="not a url", secret="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(sorted(response.json()), ["base_url", "secret"])

    def test_create_needs_every_credential(self):
        response = self.client.post(
            f"{BASE}/connections", {"provider": "fake", "name": "x"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(sorted(response.json()), ["base_url", "secret", "username"])
        self.assertEqual(self.provider.test_calls, 0)

    # read / update / delete

    def test_the_list_is_a_bare_array_of_ones_own_connections(self):
        mine = self.connection()
        self.connection(self.other, "theirs")
        response = self.client.get(f"{BASE}/connections")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c["uuid"] for c in response.json()], [str(mine.uuid)])
        self.assertNotIn("X-Has-More", response)

    def test_a_connection_of_someone_else_answers_like_one_that_does_not_exist(self):
        theirs = self.connection(self.other, "theirs")
        absent = uuid.uuid4()
        for method, suffix, kwargs in (
            ("get", "", {}),
            ("patch", "", {"data": {"name": "Mine now"}, "format": "json"}),
            ("delete", "", {}),
            ("post", "/test", {}),
            ("get", "/entries", {}),
            ("get", "/address-books", {}),
        ):
            with self.subTest(method=method, suffix=suffix):
                answer = self.assertAnswersLikeAbsent(
                    method,
                    f"{BASE}/connections/{theirs.uuid}{suffix}",
                    f"{BASE}/connections/{absent}{suffix}",
                    **kwargs,
                )
                self.assertEqual(answer.status_code, 404)
                self.assertTrue(answer.content)
        theirs.refresh_from_db()
        self.assertEqual(theirs.name, "theirs")
        self.assertEqual(self.provider.test_calls, 1)

    def test_patch_name_does_not_ask_the_remote(self):
        conn = self.connection()
        response = self.client.patch(
            f"{BASE}/connections/{conn.uuid}", {"name": "Renamed"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Renamed")
        self.assertEqual(self.provider.test_calls, 1)

    def test_put_is_not_offered(self):
        conn = self.connection()
        response = self.client.put(
            f"{BASE}/connections/{conn.uuid}", {"name": "Renamed"}, format="json"
        )
        self.assertEqual(response.status_code, 405)

    def test_patch_rejected_secret_is_a_400(self):
        conn = self.connection()
        response = self.client.patch(
            f"{BASE}/connections/{conn.uuid}", {"secret": "wrong"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "bad secret"})
        conn.refresh_from_db()
        self.assertEqual(conn.get_secret(), "good")

    def test_a_connection_keeps_its_provider(self):
        conn = self.connection()
        response = self.client.patch(
            f"{BASE}/connections/{conn.uuid}", {"provider": "webdav"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["provider"])
        # Naming the one it has changes nothing and is no error.
        response = self.client.patch(
            f"{BASE}/connections/{conn.uuid}", {"provider": "fake"}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_delete(self):
        conn = self.connection()
        response = self.client.delete(f"{BASE}/connections/{conn.uuid}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(ImportConnection.objects.exists())

    def test_delete_with_a_live_job_is_a_409(self):
        conn = self.connection()
        ImportJob.objects.create(
            connection=conn, kinds=["files"], status=ImportJob.Status.PENDING
        )
        response = self.client.delete(f"{BASE}/connections/{conn.uuid}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("stop it", response.json()["detail"])
        self.assertTrue(ImportConnection.objects.filter(pk=conn.pk).exists())

    # test

    def test_a_check_answers_the_connection_whether_the_remote_agrees_or_not(self):
        conn = self.connection()
        response = self.client.post(f"{BASE}/connections/{conn.uuid}/test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["last_error"], "")

        self.provider.valid_secret = "rotated"
        response = self.client.post(f"{BASE}/connections/{conn.uuid}/test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uuid"], str(conn.uuid))
        self.assertEqual(response.json()["last_error"], "bad secret")
        conn.refresh_from_db()
        self.assertEqual(conn.last_error, "bad secret")

    def test_a_secret_changed_during_a_check_keeps_the_result_of_its_own(self):
        """A PATCH rotates the secret while the remote is being asked about
        the old one: the old one's refusal is not written over the new one,
        which its own check verified, and the answer is the row as stored."""
        conn = self.connection()
        real_test = self.provider.test_connection

        def patched_meanwhile(connection):
            if connection.get_secret() == "good":
                self.provider.valid_secret = "rotated"
                response = self.client.patch(
                    f"{BASE}/connections/{conn.uuid}",
                    {"secret": "rotated"},
                    format="json",
                )
                self.assertEqual(response.status_code, 200)
            return real_test(connection)

        with mock.patch.object(self.provider, "test_connection", patched_meanwhile):
            response = self.client.post(f"{BASE}/connections/{conn.uuid}/test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["last_error"], "")
        conn.refresh_from_db()
        self.assertEqual(conn.last_error, "")
        self.assertEqual(conn.get_secret(), "rotated")

    def test_a_connection_deleted_during_a_check_answers_like_an_absent_one(self):
        conn = self.connection()
        url = f"{BASE}/connections/{conn.uuid}/test"
        real_test = self.provider.test_connection

        def deleted_meanwhile(connection):
            ImportConnection.objects.filter(pk=conn.pk).delete()
            return real_test(connection)

        with mock.patch.object(self.provider, "test_connection", deleted_meanwhile):
            deleted = self.client.post(url)
        absent = self.client.post(url)
        self.assertEqual(deleted.status_code, 404)
        self.assertEqual(deleted.content, absent.content)

    # the remote, listed

    def test_entries_list_one_level_folders_first(self):
        conn = self.connection()
        response = self.client.get(f"{BASE}/connections/{conn.uuid}/entries")
        self.assertEqual(response.status_code, 200)
        entries = response.json()
        self.assertEqual(
            [e["name"] for e in entries], ["alpha", "Zeta", "A.txt", "b.txt"]
        )
        self.assertEqual(
            entries[2],
            {
                "remote_id": "/A.txt",
                "path": "/A.txt",
                "name": "A.txt",
                "is_dir": False,
                "size": 1,
                "modified_at": None,
                "etag": "",
                "mime_type": "",
            },
        )
        self.assertNotIn("X-Has-More", response)

        response = self.client.get(
            f"{BASE}/connections/{conn.uuid}/entries", {"path": "alpha/"}
        )
        self.assertEqual(
            [(e["remote_id"], e["path"]) for e in response.json()],
            [("/alpha/deep.txt", "/alpha/deep.txt")],
        )

    def test_entries_refuse_dot_segments(self):
        conn = self.connection()
        response = self.client.get(
            f"{BASE}/connections/{conn.uuid}/entries", {"path": "/alpha/../../ocs"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["path"])
        self.assertIsNone(self.provider.last_source)

    def test_a_folder_the_remote_cannot_list_is_a_400_with_its_message(self):
        conn = self.connection()
        self.provider.fail_list = {"/alpha"}
        response = self.client.get(
            f"{BASE}/connections/{conn.uuid}/entries", {"path": "/alpha"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "cannot list /alpha"})

    def test_address_books_are_a_bare_array(self):
        conn = self.connection()
        response = self.client.get(f"{BASE}/connections/{conn.uuid}/address-books")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [{"remote_id": "/contacts", "name": "Contacts", "description": ""}],
        )
