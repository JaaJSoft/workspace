from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File
from workspace.users.models import GroupVisibility, UserSetting
from workspace.users.services.settings import get_setting, set_setting

User = get_user_model()


class UserTestMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            password="Str0ngP@ss!",
            email="alice@example.com",
            first_name="Alice",
            last_name="Smith",
        )
        self.client.force_authenticate(self.user)


# ── UserListView ────────────────────────────────────────────────


class UserListTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users"

    def setUp(self):
        super().setUp()
        self.bob = User.objects.create_user(
            username="bob",
            password="pass",
            first_name="Bob",
            last_name="Jones",
        )
        self.carol = User.objects.create_user(
            username="carol",
            password="pass",
            first_name="Carol",
            last_name="Bobson",
        )

    def _usernames(self, **params):
        resp = self.client.get(self.URL, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row["username"] for row in resp.json()]

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL, {"q": "bob"})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_lists_the_people_by_username_the_caller_included(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [row["username"] for row in resp.json()], ["alice", "bob", "carol"]
        )
        self.assertEqual(resp["X-Has-More"], "false")

    def test_a_row_is_the_summary_of_a_user(self):
        resp = self.client.get(self.URL, {"q": "jones"})
        self.assertEqual(
            resp.json(),
            [
                {
                    "id": self.bob.pk,
                    "username": "bob",
                    "first_name": "Bob",
                    "last_name": "Jones",
                    "avatar_url": f"/api/v1/users/{self.bob.pk}/avatar",
                }
            ],
        )

    def test_q_matches_username_first_and_last_name_ignoring_accents(self):
        self.carol.first_name = "Élodie"
        self.carol.save()
        self.assertEqual(self._usernames(q="bob"), ["bob", "carol"])
        self.assertEqual(self._usernames(q="JONES"), ["bob"])
        self.assertEqual(self._usernames(q="elodie"), ["carol"])
        self.assertEqual(self._usernames(q="b"), ["bob", "carol"])
        self.assertEqual(self._usernames(q="nobody"), [])

    def test_leaves_out_inactive_accounts_and_bots(self):
        from workspace.ai.models import BotProfile

        self.bob.is_active = False
        self.bob.save()
        bot_user = User.objects.create_user(username="botuser", password="pass")
        BotProfile.objects.create(user=bot_user, system_prompt="hi")
        self.assertEqual(self._usernames(), ["alice", "carol"])

    def test_is_paged_by_limit_and_offset(self):
        resp = self.client.get(self.URL, {"limit": 2, "count": "true"})
        self.assertEqual([row["username"] for row in resp.json()], ["alice", "bob"])
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual(resp["X-Total-Count"], "3")
        self.assertEqual(self._usernames(limit=2, offset=2), ["carol"])

    def test_a_malformed_limit_is_a_400_naming_it(self):
        for value in ("abc", "5000"):
            with self.subTest(value=value):
                resp = self.client.get(self.URL, {"limit": value})
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["limit"])


# ── UserDetailView ──────────────────────────────────────────────


class UserDetailTests(UserTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.bob = User.objects.create_user(
            username="bob", password="pass", first_name="Bob", last_name="Jones"
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _url(self, user_id):
        return f"/api/v1/users/{user_id}"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self._url(self.bob.pk))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_reads_the_summary_and_whether_the_user_is_around(self):
        resp = self.client.get(self._url(self.bob.pk))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "id": self.bob.pk,
                "username": "bob",
                "first_name": "Bob",
                "last_name": "Jones",
                "avatar_url": f"/api/v1/users/{self.bob.pk}/avatar",
                "status": "offline",
                "last_seen_at": None,
            },
        )

    def test_shows_someone_who_was_just_around(self):
        from workspace.users.services import presence

        presence.touch(self.bob.pk)
        data = self.client.get(self._url(self.bob.pk)).json()
        self.assertEqual(data["status"], "online")
        self.assertTrue(data["last_seen_at"].endswith("Z"))

    def test_the_status_follows_the_sighting_the_answer_shows(self):
        # Seen four minutes ago by the presence table, with nothing in the
        # cache: not "offline" next to a sighting that says "away".
        from datetime import timedelta

        from django.utils import timezone

        from workspace.users.models import UserPresence

        UserPresence.objects.create(
            user=self.bob, last_seen=timezone.now() - timedelta(minutes=4)
        )
        data = self.client.get(self._url(self.bob.pk)).json()
        self.assertEqual(data["status"], "away")
        self.assertIsNotNone(data["last_seen_at"])

    def test_someone_invisible_reads_like_someone_who_left(self):
        # The sighting stops moving the moment they hide: it must not follow
        # what they do afterwards, nor go missing, which would give them away.
        from workspace.users.services import presence

        presence.touch(self.bob.pk)
        before = self.client.get(self._url(self.bob.pk)).json()
        self.assertEqual(before["status"], "online")
        presence.set_manual_status(self.bob, "invisible")
        presence.touch(self.bob.pk)
        after = self.client.get(self._url(self.bob.pk)).json()
        self.assertEqual(after["status"], "offline")
        self.assertEqual(after["last_seen_at"], before["last_seen_at"])
        self.assertNotIn("manual_status", after)

    def test_an_assistant_reads_as_one(self):
        from workspace.ai.models import BotProfile

        BotProfile.objects.create(user=self.bob, system_prompt="hi")
        data = self.client.get(self._url(self.bob.pk)).json()
        self.assertEqual(data["status"], "bot")

    def test_keeps_what_is_only_the_users_own(self):
        data = self.client.get(self._url(self.bob.pk)).json()
        for private in ("email", "date_joined", "last_login", "manual_status"):
            self.assertNotIn(private, data)

    def test_a_deactivated_account_answers_like_one_that_does_not_exist(self):
        self.bob.is_active = False
        self.bob.save()
        hidden = self.client.get(self._url(self.bob.pk))
        absent = self.client.get(self._url(987654))
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )


# ── UserMeView ──────────────────────────────────────────────────


class UserMeTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/me"

    def setUp(self):
        super().setUp()
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_the_callers_own_account(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(
            data,
            {
                "id": self.user.pk,
                "username": "alice",
                "first_name": "Alice",
                "last_name": "Smith",
                "avatar_url": f"/api/v1/users/{self.user.pk}/avatar",
                "status": "offline",
                "last_seen_at": None,
                "email": "alice@example.com",
                "date_joined": data["date_joined"],
                "last_login": None,
                "manual_status": "auto",
            },
        )
        self.assertTrue(data["date_joined"].endswith("Z"))

    def test_patch_sets_the_status_the_caller_shows(self):
        from workspace.users.services import presence

        for chosen in ("auto", "online", "away", "busy", "invisible"):
            with self.subTest(chosen=chosen):
                resp = self.client.patch(
                    self.URL, {"manual_status": chosen}, format="json"
                )
                self.assertEqual(resp.status_code, 200, resp.content)
                self.assertEqual(resp.json()["manual_status"], chosen)
                self.assertEqual(resp.json()["username"], "alice")
                self.assertEqual(presence.get_manual_status(self.user.pk), chosen)
        self.assertEqual(self.client.get(self.URL).json()["manual_status"], "invisible")

    def test_an_unknown_status_is_refused_under_its_field(self):
        resp = self.client.patch(self.URL, {"manual_status": "bogus"}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["manual_status"])

    def test_patch_changes_nothing_else_of_the_account(self):
        resp = self.client.patch(
            self.URL,
            {"username": "mallory", "email": "m@example.com", "id": 99},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "alice")
        self.assertEqual(self.user.email, "alice@example.com")

    def test_put_is_not_offered(self):
        resp = self.client.put(self.URL, {"manual_status": "busy"}, format="json")
        self.assertEqual(resp.status_code, 405)


# ── PasswordRulesView ──────────────────────────────────────────


class PasswordRulesTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/password-rules"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_the_rules_as_a_bare_array(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        rules = resp.json()
        self.assertIsInstance(rules, list)
        self.assertTrue(rules)
        for rule in rules:
            self.assertEqual(list(rule), ["code", "text", "value"])
        by_code = {rule["code"]: rule for rule in rules}
        self.assertIsInstance(by_code["min_length"]["value"], int)
        self.assertIsNone(by_code["numeric"]["value"])


# ── PasswordView ────────────────────────────────────────────────


class PasswordTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/me/password"
    CHANGE = {"current_password": "Str0ngP@ss!", "new_password": "N3wStr0ng!Pass"}

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.put(self.URL, {})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_both_passwords_are_required(self):
        resp = self.client.put(self.URL, {}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(sorted(resp.json()), ["current_password", "new_password"])

    def test_a_wrong_current_password_is_refused_under_its_field(self):
        resp = self.client.put(
            self.URL, {**self.CHANGE, "current_password": "wrongpass"}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["current_password"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Str0ngP@ss!"))

    def test_a_weak_new_password_is_refused_under_its_field(self):
        resp = self.client.put(
            self.URL, {**self.CHANGE, "new_password": "123"}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["new_password"])
        self.assertGreater(len(resp.json()["new_password"]), 1)

    @override_settings(
        PASSWORD_HASHERS=[
            "django.contrib.auth.hashers.PBKDF2PasswordHasher",
            "django.contrib.auth.hashers.MD5PasswordHasher",
        ]
    )
    def test_a_refused_change_leaves_the_stored_hash_alone(self):
        # A hash due for an upgrade: checking the current password must not
        # rewrite it, or the session no longer matches and is signed out.
        stored = make_password("Str0ngP@ss!", hasher="md5")
        User.objects.filter(pk=self.user.pk).update(password=stored)
        self.user.refresh_from_db()
        self.client.force_authenticate(self.user)

        resp = self.client.put(
            self.URL, {**self.CHANGE, "new_password": "123"}, format="json"
        )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["new_password"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, stored)

    def test_successful_change_answers_204(self):
        resp = self.client.put(self.URL, self.CHANGE, format="json")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("N3wStr0ng!Pass"))

    def test_post_is_not_offered(self):
        resp = self.client.post(self.URL, self.CHANGE, format="json")
        self.assertEqual(resp.status_code, 405)

    def test_session_preserved_after_change(self):
        # Use session-based client instead of force_authenticate
        session_client = self.client_class()
        session_client.login(username="alice", password="Str0ngP@ss!")
        resp = session_client.put(self.URL, self.CHANGE, format="json")
        self.assertEqual(resp.status_code, 204)
        # Session should still be valid
        resp2 = session_client.get("/api/v1/users/me")
        self.assertEqual(resp2.status_code, 200)

    def test_change_writes_only_the_password(self):
        # The view holds the user loaded with the request; a profile edit
        # landing meanwhile must survive the password write.
        User.objects.filter(pk=self.user.pk).update(
            first_name="Alicia", email="alicia@example.com"
        )

        resp = self.client.put(self.URL, self.CHANGE, format="json")

        self.assertEqual(resp.status_code, 204)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("N3wStr0ng!Pass"))
        self.assertEqual(self.user.first_name, "Alicia")
        self.assertEqual(self.user.email, "alicia@example.com")


# ── UserAvatarRetrieveView ──────────────────────────────────────


class UserAvatarRetrieveTests(UserTestMixin, APITestCase):
    def _url(self, user_id):
        return f"/api/v1/users/{user_id}/avatar"

    def test_returns_404_for_nonexistent_user(self):
        resp = self.client.get(self._url(99999))
        self.assertEqual(resp.status_code, 404)

    @patch("workspace.users.views.default_storage")
    def test_returns_404_when_no_avatar(self, mock_storage):
        mock_storage.exists.return_value = False
        resp = self.client.get(self._url(self.user.pk))
        self.assertEqual(resp.status_code, 404)

    @patch("workspace.users.views.default_storage")
    @patch("workspace.users.views.avatar_service")
    def test_returns_avatar_when_exists(self, mock_avatar_svc, mock_storage):
        mock_storage.exists.return_value = True
        mock_storage.open.return_value = BytesIO(b"fake-webp-data")
        mock_avatar_svc.get_avatar_path.return_value = "avatars/1.webp"
        mock_avatar_svc.get_avatar_etag.return_value = "abc123"

        resp = self.client.get(self._url(self.user.pk))
        self.assertEqual(resp.status_code, 200)

    @patch("workspace.users.views.default_storage")
    @patch("workspace.users.views.avatar_service")
    def test_returns_304_with_matching_etag(self, mock_avatar_svc, mock_storage):
        mock_storage.exists.return_value = True
        mock_avatar_svc.get_avatar_path.return_value = "avatars/1.webp"
        mock_avatar_svc.get_avatar_etag.return_value = "abc123"

        resp = self.client.get(
            self._url(self.user.pk),
            HTTP_IF_NONE_MATCH='"abc123"',
        )
        self.assertEqual(resp.status_code, 304)

    def test_returns_404_for_inactive_user(self):
        inactive = User.objects.create_user(
            username="gone", password="pass", is_active=False
        )
        resp = self.client.get(self._url(inactive.pk))
        self.assertEqual(resp.status_code, 404)

    def test_bot_without_avatar_gets_the_default_bot_picture(self):
        from workspace.ai.models import BotProfile

        bot = User.objects.create_user(username="helper-bot")
        BotProfile.objects.create(user=bot)

        resp = self.client.get(self._url(bot.pk))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "image/svg+xml")
        self.assertIn(b"<svg", resp.content)


# ── UserAvatarView ──────────────────────────────────────────────


class UserAvatarTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/me/avatar"

    def _make_image(self, fmt="PNG", size=(100, 100)):
        buf = BytesIO()
        img = Image.new("RGB", size, color="red")
        img.save(buf, format=fmt)
        buf.seek(0)
        buf.name = f"avatar.{fmt.lower()}"
        return buf

    def _put(self, **overrides):
        body = {"file": self._make_image(), "crop_x": 0, "crop_y": 0}
        body.update({"crop_w": 50, "crop_h": 50})
        body.update(overrides)
        body = {key: value for key, value in body.items() if value is not None}
        return self.client.put(self.URL, body, format="multipart")

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.put(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_no_file_is_refused_under_its_field(self):
        resp = self._put(file=None)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["file"])

    def test_unsupported_content_type_is_refused_under_its_field(self):
        buf = BytesIO(b"not-an-image")
        buf.name = "avatar.bmp"
        resp = self._put(file=buf)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["file"])

    @patch("workspace.common.serializers.AVATAR_MAX_SIZE", 10)
    def test_oversized_image_is_refused_under_its_field(self):
        resp = self._put()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["file"])

    def test_a_crop_side_that_is_no_number_or_empty_is_named(self):
        for overrides, field in (
            ({"crop_x": "abc"}, "crop_x"),
            ({"crop_w": 0}, "crop_w"),
            ({"crop_h": "nan"}, "crop_h"),
        ):
            with self.subTest(overrides=overrides):
                resp = self._put(**overrides)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), [field])

    def test_a_crop_far_larger_than_the_picture_is_refused(self):
        for overrides in ({"crop_w": 20000, "crop_h": 20000}, {"crop_w": "1e300"}):
            with self.subTest(overrides=overrides):
                resp = self._put(**overrides)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()), ["file"])

    def test_malformed_image_returns_400(self):
        # Bytes pass the content-type/size guards but PIL can't decode them
        # (raises UnidentifiedImageError, an OSError subclass). Without
        # the try/except in the view this propagates as a 500.
        bad = SimpleUploadedFile(
            "avatar.png",
            b"not-actually-a-png",
            content_type="image/png",
        )
        resp = self._put(file=bad)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(resp.json()), ["file"])

    def test_upload_sets_the_avatar_everyone_reads(self):
        from workspace.users.services import avatar

        self.addCleanup(avatar.delete_avatar, self.user)
        self.addCleanup(cache.clear)
        resp = self._put()
        self.assertEqual(resp.status_code, 204, resp.content)
        self.assertEqual(resp.content, b"")
        self.assertTrue(avatar.has_avatar(self.user))
        served = self.client.get(f"/api/v1/users/{self.user.pk}/avatar")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served["Content-Type"], "image/webp")
        # Read to its end, which closes the file before the cleanup removes it:
        # a streamed response closed by hand also closes the test's connection.
        body = served.getvalue()
        self.assertEqual((body[:4], body[8:12]), (b"RIFF", b"WEBP"))

    def test_post_is_not_offered(self):
        resp = self.client.post(self.URL, {}, format="multipart")
        self.assertEqual(resp.status_code, 405)

    @patch("workspace.users.views.avatar_service")
    def test_delete_avatar(self, mock_svc):
        resp = self.client.delete(self.URL)
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.content, b"")
        mock_svc.delete_avatar.assert_called_once_with(self.user)


# ── UserPresenceView ────────────────────────────────────────────


class UserPresenceTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/presence"

    def setUp(self):
        super().setUp()
        cache.clear()
        patcher = patch(
            "workspace.users.services.presence_stream.instance_statuses",
            return_value={7: "online", 8: "bot"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.post(self.URL, {"ids": [7]}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_the_status_of_each_listed_user(self):
        resp = self.client.post(self.URL, {"ids": [7, 8, 9]}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"7": "online", "8": "bot", "9": "offline"})

    def test_listed_users_join_the_callers_stream(self):
        from workspace.users.services.presence_stream import watched_user_ids

        with patch("workspace.core.sse_registry.notify_sse") as notify:
            self.client.post(self.URL, {"ids": [7, 9]}, format="json")
        self.assertEqual(watched_user_ids(self.user.pk), {7, 9, self.user.pk})
        notify.assert_called_once_with("presence", self.user.pk)

    def test_already_watched_users_do_not_wake_the_stream(self):
        self.client.post(self.URL, {"ids": [7]}, format="json")
        with patch("workspace.core.sse_registry.notify_sse") as notify:
            self.client.post(self.URL, {"ids": [7]}, format="json")
        notify.assert_not_called()

    def test_rejects_malformed_or_oversized_lists(self):
        from workspace.users.services.presence_stream import MAX_IDS_PER_REQUEST

        for body in (
            {},
            {"ids": []},
            {"ids": ["abc"]},
            {"ids": [0]},
            {"ids": list(range(1, MAX_IDS_PER_REQUEST + 2))},
        ):
            resp = self.client.post(self.URL, body, format="json")
            self.assertEqual(resp.status_code, 400, body)


# ── SettingsListView ────────────────────────────────────────────


class SettingsListTests(UserTestMixin, APITestCase):
    URL = "/api/v1/settings"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_empty(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])
        self.assertNotIn("X-Has-More", resp)

    def test_list_returns_settings(self):
        UserSetting.objects.create(
            user=self.user, module="core", key="theme", value="dark"
        )
        UserSetting.objects.create(
            user=self.user, module="core", key="lang", value="fr"
        )
        resp = self.client.get(self.URL)
        self.assertEqual(
            resp.json(),
            [
                {"module": "core", "key": "lang", "value": "fr"},
                {"module": "core", "key": "theme", "value": "dark"},
            ],
        )

    def test_filter_by_module(self):
        UserSetting.objects.create(
            user=self.user, module="core", key="theme", value="dark"
        )
        UserSetting.objects.create(user=self.user, module="mail", key="sig", value="hi")
        resp = self.client.get(self.URL, {"module": "core"})
        self.assertEqual([row["module"] for row in resp.json()], ["core"])
        resp = self.client.get(self.URL, {"module": "core,mail"})
        self.assertEqual([row["module"] for row in resp.json()], ["core", "mail"])

    def test_does_not_return_other_users_settings(self):
        other = User.objects.create_user(username="other", password="pass")
        UserSetting.objects.create(user=other, module="core", key="theme", value="dark")
        resp = self.client.get(self.URL)
        self.assertEqual(resp.json(), [])


# ── SettingDetailView ───────────────────────────────────────────


class SettingDetailTests(UserTestMixin, APITestCase):
    def _url(self, module, key):
        return f"/api/v1/settings/{module}/{key}"

    def test_get_nonexistent_returns_404(self):
        resp = self.client.get(self._url("core", "missing"))
        self.assertEqual(resp.status_code, 404)

    def test_get_existing(self):
        UserSetting.objects.create(
            user=self.user, module="core", key="theme", value="dark"
        )
        resp = self.client.get(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["value"], "dark")

    def test_put_creates_setting(self):
        resp = self.client.put(
            self._url("core", "theme"),
            {"value": "dark"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["value"], "dark")
        self.assertTrue(
            UserSetting.objects.filter(
                user=self.user,
                module="core",
                key="theme",
            ).exists()
        )

    def test_put_updates_existing(self):
        UserSetting.objects.create(
            user=self.user, module="core", key="theme", value="light"
        )
        resp = self.client.put(
            self._url("core", "theme"),
            {"value": "dark"},
            format="json",
        )
        self.assertEqual(resp.data["value"], "dark")

    def test_put_json_value(self):
        value = {"columnOrder": ["name", "size"], "columnVisibility": {"size": False}}
        resp = self.client.put(
            self._url("files", "table_controls"), {"value": value}, format="json"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["value"], value)

    def test_delete_existing(self):
        UserSetting.objects.create(
            user=self.user, module="core", key="theme", value="dark"
        )
        resp = self.client.delete(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(
            UserSetting.objects.filter(
                user=self.user,
                module="core",
                key="theme",
            ).exists()
        )

    def test_delete_nonexistent_returns_404(self):
        resp = self.client.delete(self._url("core", "missing"))
        self.assertEqual(resp.status_code, 404)

    def test_cannot_access_other_users_setting(self):
        other = User.objects.create_user(username="other", password="pass")
        UserSetting.objects.create(user=other, module="core", key="theme", value="dark")
        resp = self.client.get(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 404)

    def test_get_sees_fresh_value_after_put(self):
        self.client.get(self._url("core", "theme"))  # warm any cache (404 path)
        self.client.put(self._url("core", "theme"), {"value": "dark"}, format="json")
        resp = self.client.get(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["value"], "dark")

    def test_get_returns_404_after_delete(self):
        self.client.put(self._url("core", "theme"), {"value": "dark"}, format="json")
        self.client.get(self._url("core", "theme"))  # warm any cache
        self.client.delete(self._url("core", "theme"))
        resp = self.client.get(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 404)

    def test_put_invalidates_cache_so_get_setting_sees_fresh_value(self):
        # Prime the cache with the default-miss sentinel.
        self.assertEqual(
            get_setting(self.user, "core", "theme", default="light"), "light"
        )

        resp = self.client.put(
            self._url("core", "theme"), {"value": "dark"}, format="json"
        )
        self.assertEqual(resp.status_code, 200)

        # Without cache invalidation, this returns the stale 'light' default.
        self.assertEqual(get_setting(self.user, "core", "theme"), "dark")

    def test_delete_invalidates_cache_so_get_setting_sees_removal(self):
        set_setting(self.user, "core", "theme", "dark")
        self.assertEqual(get_setting(self.user, "core", "theme"), "dark")

        resp = self.client.delete(self._url("core", "theme"))
        self.assertEqual(resp.status_code, 204)

        # Without cache invalidation, this still returns the stale 'dark'.
        self.assertEqual(
            get_setting(self.user, "core", "theme", default="fallback"), "fallback"
        )

    def tearDown(self):
        cache.clear()


# ── SettingsModuleView (bulk read / write) ──────────────────────


class SettingsModuleTests(UserTestMixin, APITestCase):
    def _url(self, module):
        return f"/api/v1/settings/{module}"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self._url("core"))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_get_returns_empty_dict_when_module_has_no_settings(self):
        resp = self.client.get(self._url("core"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {})

    def test_get_returns_all_keys_in_module_as_flat_dict(self):
        set_setting(self.user, "core", "theme", "dark")
        set_setting(self.user, "core", "light_theme", "nord")
        set_setting(self.user, "mail", "sig", "hi")  # other module: must not leak in

        resp = self.client.get(self._url("core"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"theme": "dark", "light_theme": "nord"})

    def test_get_does_not_return_other_users_settings(self):
        other = User.objects.create_user(username="other", password="pass")
        set_setting(other, "core", "theme", "dark")
        resp = self.client.get(self._url("core"))
        self.assertEqual(resp.data, {})

    def test_patch_creates_multiple_settings_in_one_request(self):
        resp = self.client.patch(
            self._url("core"),
            {"theme": "dracula", "light_theme": "nord", "dark_theme": "dracula"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.data,
            {"theme": "dracula", "light_theme": "nord", "dark_theme": "dracula"},
        )
        self.assertEqual(
            UserSetting.objects.filter(user=self.user, module="core").count(),
            3,
        )

    def test_patch_updates_existing_settings(self):
        set_setting(self.user, "core", "theme", "light")
        set_setting(self.user, "core", "light_theme", "light")

        resp = self.client.patch(
            self._url("core"),
            {"theme": "nord", "light_theme": "nord"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"theme": "nord", "light_theme": "nord"})

    def test_patch_rejects_non_object_body(self):
        resp = self.client.patch(
            self._url("core"),
            [{"theme": "dark"}],  # list at top-level, not an object
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_patch_accepts_empty_body_as_no_op(self):
        resp = self.client.patch(self._url("core"), {}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {})
        self.assertFalse(UserSetting.objects.filter(user=self.user).exists())

    def test_patch_invalidates_module_cache_so_subsequent_get_is_fresh(self):
        # Prime the module-level cache with an empty result.
        self.assertEqual(
            get_setting(self.user, "core", "theme", default="light"), "light"
        )

        resp = self.client.patch(
            self._url("core"),
            {"theme": "dracula"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)

        # Without cache invalidation by ``set_setting``, this would still
        # return the stale 'light' default.
        self.assertEqual(get_setting(self.user, "core", "theme"), "dracula")

    def tearDown(self):
        cache.clear()


# ── MembershipListView ──────────────────────────────────────────────


class MembershipListTests(UserTestMixin, APITestCase):
    URL = "/api/v1/users/me/groups"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_returns_empty_when_no_groups(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_returns_user_groups(self):
        group = Group.objects.create(name="Engineering")
        self.user.groups.add(group)
        resp = self.client.get(self.URL)
        self.assertEqual(
            resp.json(),
            [{"id": group.pk, "name": "Engineering", "has_folder": False}],
        )

    def test_has_folder_annotation(self):
        group = Group.objects.create(name="Team")
        self.user.groups.add(group)
        # Create a root folder for the group
        File.objects.create(
            owner=self.user,
            name="Team Folder",
            node_type=File.NodeType.FOLDER,
            group=group,
            parent=None,
        )
        resp = self.client.get(self.URL)
        self.assertTrue(resp.data[0]["has_folder"])

    def test_a_file_at_the_root_of_a_group_is_not_its_folder(self):
        group = Group.objects.create(name="Team")
        self.user.groups.add(group)
        File.objects.create(
            owner=self.user,
            name="notes.txt",
            node_type=File.NodeType.FILE,
            group=group,
            parent=None,
        )
        resp = self.client.get(self.URL)
        self.assertFalse(resp.json()[0]["has_folder"])

    def test_does_not_return_other_users_groups(self):
        other = User.objects.create_user(username="other", password="pass")
        group = Group.objects.create(name="Secret")
        other.groups.add(group)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.data, [])


# ── GroupListView ───────────────────────────────────────────────


class GroupListTests(UserTestMixin, APITestCase):
    """Every group, not only the caller's: a file is shared with any team.
    A hidden group is listed to its members only."""

    URL = "/api/v1/groups"

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(None)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_lists_every_group_sorted_by_name(self):
        Group.objects.create(name="Zulu")
        Group.objects.create(name="alpha")
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([g["name"] for g in resp.data], ["alpha", "Zulu"])
        self.assertEqual(set(resp.data[0]), {"id", "name"})

    def test_includes_groups_the_caller_is_not_in(self):
        other = User.objects.create_user(username="other", password="pass")
        group = Group.objects.create(name="Secret")
        other.groups.add(group)
        resp = self.client.get(self.URL)
        self.assertEqual([g["id"] for g in resp.data], [group.pk])

    def test_leaves_out_a_hidden_group_the_caller_is_not_in(self):
        visible = Group.objects.create(name="Everyone")
        council = Group.objects.create(name="Council")
        GroupVisibility.objects.create(group=council, is_hidden=True)
        resp = self.client.get(self.URL)
        self.assertEqual([g["id"] for g in resp.data], [visible.pk])

    def test_lists_a_hidden_group_to_its_members(self):
        council = Group.objects.create(name="Council")
        GroupVisibility.objects.create(group=council, is_hidden=True)
        self.user.groups.add(council)
        resp = self.client.get(self.URL)
        self.assertEqual([g["id"] for g in resp.data], [council.pk])
