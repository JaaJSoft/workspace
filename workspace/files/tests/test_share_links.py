import secrets
import uuid
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.files.models import File, FileShare, FileShareLink
from workspace.files.services import trash, tree

User = get_user_model()


class FileShareLinkModelTests(TestCase):
    """Tests for the FileShareLink model."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner", email="owner@example.com", password="pass123"
        )
        self.file = File.objects.create(
            owner=self.user,
            name="doc.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )

    def test_create_share_link(self):
        link = FileShareLink.objects.create(
            file=self.file,
            created_by=self.user,
        )
        self.assertEqual(link.file, self.file)
        self.assertEqual(link.created_by, self.user)
        self.assertGreater(len(link.token), 0)
        self.assertEqual(link.password, "")
        self.assertIsNone(link.expires_at)
        self.assertEqual(link.view_count, 0)
        self.assertIsNone(link.last_accessed_at)

    def test_token_auto_generated(self):
        link1 = FileShareLink.objects.create(file=self.file, created_by=self.user)
        link2 = FileShareLink.objects.create(file=self.file, created_by=self.user)
        self.assertNotEqual(link1.token, link2.token)

    def test_token_unique_constraint(self):
        token = secrets.token_urlsafe(24)
        FileShareLink.objects.create(file=self.file, created_by=self.user, token=token)
        with self.assertRaises(IntegrityError):
            FileShareLink.objects.create(
                file=self.file, created_by=self.user, token=token
            )

    def test_cascade_delete_file(self):
        FileShareLink.objects.create(file=self.file, created_by=self.user)
        self.file.delete()
        self.assertEqual(FileShareLink.objects.count(), 0)

    def test_multiple_links_per_file(self):
        FileShareLink.objects.create(file=self.file, created_by=self.user)
        FileShareLink.objects.create(file=self.file, created_by=self.user)
        self.assertEqual(FileShareLink.objects.filter(file=self.file).count(), 2)


class ShareLinkAPITests(APITestCase):
    """Tests for the share link owner API endpoints."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner", email="owner@example.com", password="pass123"
        )
        self.other_user = User.objects.create_user(
            username="other", email="other@example.com", password="pass123"
        )
        self.file = File.objects.create(
            owner=self.user,
            name="test.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
        )
        self.file.content = ContentFile(b"Hello World", name="test.txt")
        self.file.size = 11
        self.file.save()

    def test_create_share_link_no_options(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIn("token", resp.data)
        self.assertIn("url", resp.data)
        self.assertFalse(resp.data["has_password"])
        self.assertIsNone(resp.data["expires_at"])

    def test_create_share_link_with_expiration(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links",
            {"expires_at": "2026-12-31T23:59:59Z"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIsNotNone(resp.data["expires_at"])

    def test_the_expiry_is_stored_as_the_instant_it_names(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links",
            {"expires_at": "2026-12-31T23:59:59+02:00"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        link = FileShareLink.objects.get(uuid=resp.data["uuid"])
        self.assertEqual(
            link.expires_at, datetime(2026, 12, 31, 21, 59, 59, tzinfo=UTC)
        )

    def test_options_of_the_wrong_type_are_refused(self):
        self.client.force_authenticate(user=self.user)
        for options in (
            {"expires_at": "next week"},
            {"expires_at": 12},
            {"mode": "everything"},
            {"max_file_count": "many"},
            {"max_file_bytes": [1]},
            {"password": ["secret"]},
        ):
            with self.subTest(options=options):
                resp = self.client.post(
                    f"/api/v1/files/{self.file.uuid}/share-links",
                    options,
                    format="json",
                )
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(FileShareLink.objects.exists())

    def test_create_share_link_with_password(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links",
            {"password": "secret123"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(resp.data["has_password"])
        self.assertNotIn("password", resp.data)

    def test_create_share_link_on_a_file_out_of_reach(self):
        self.client.force_authenticate(user=self.other_user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_list_share_links(self):
        self.client.force_authenticate(user=self.user)
        self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        resp = self.client.get(f"/api/v1/files/{self.file.uuid}/share-links")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 2)

    def test_list_share_links_of_a_file_out_of_reach(self):
        self.client.force_authenticate(user=self.other_user)
        resp = self.client.get(f"/api/v1/files/{self.file.uuid}/share-links")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_delete_share_link(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        link_uuid = resp.data["uuid"]
        resp = self.client.delete(f"/api/v1/files/share-links/{link_uuid}")
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(FileShareLink.objects.count(), 0)

    def test_get_one_share_link(self):
        self.client.force_authenticate(user=self.user)
        created = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        resp = self.client.get(f"/api/v1/files/share-links/{created.data['uuid']}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json(), created.json())
        self.assertEqual(
            resp.data["qrcode_url"],
            f"/api/v1/files/share-links/{created.data['uuid']}/qrcode",
        )

    def test_someone_elses_link_answers_like_an_unknown_one(self):
        link = FileShareLink.objects.create(file=self.file, created_by=self.user)
        self.client.force_authenticate(user=self.other_user)
        for method in ("get", "delete"):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                hidden = call(f"/api/v1/files/share-links/{link.uuid}")
                absent = call(f"/api/v1/files/share-links/{uuid.uuid4()}")
                self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
        self.assertEqual(FileShareLink.objects.count(), 1)

    def test_delete_nonexistent_share_link(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.delete(f"/api/v1/files/share-links/{uuid.uuid4()}")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)


class ShareLinkOwnershipTests(APITestCase):
    """A public link is its owner's alone: seeing the node is not managing
    its links."""

    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="pass123")
        self.member = User.objects.create_user(username="member", password="pass123")
        self.sharee = User.objects.create_user(username="sharee", password="pass123")
        team = Group.objects.create(name="Team")
        self.owner.groups.add(team)
        self.member.groups.add(team)
        root = tree.create_folder(self.owner, "Team", group=team)
        self.file = tree.create_file(
            self.owner, "plan.txt", parent=root, content=ContentFile(b"plan")
        )
        FileShare.objects.create(
            file=self.file,
            shared_by=self.owner,
            shared_with=self.sharee,
            permission=FileShare.Permission.READ_WRITE,
        )
        self.link = FileShareLink.objects.create(file=self.file, created_by=self.owner)
        self.links_url = f"/api/v1/files/{self.file.uuid}/share-links"

    def test_who_sees_the_file_without_owning_it_is_refused(self):
        for user in (self.member, self.sharee):
            self.client.force_authenticate(user=user)
            with self.subTest(user=user.username):
                listed = self.client.get(self.links_url)
                created = self.client.post(self.links_url, {}, format="json")
                self.assertEqual(listed.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(created.status_code, status.HTTP_403_FORBIDDEN)
                self.assertIn("detail", listed.json())
                self.assertNotIn(self.link.token, listed.content.decode())
        self.assertEqual(FileShareLink.objects.count(), 1)

    def test_the_file_says_who_manages_its_links(self):
        # What the share dialog reads to show the public links, or not.
        for user, permission, answer in (
            (self.owner, "manage", status.HTTP_200_OK),
            (self.member, "edit", status.HTTP_403_FORBIDDEN),
            (self.sharee, "write", status.HTTP_403_FORBIDDEN),
        ):
            self.client.force_authenticate(user=user)
            with self.subTest(user=user.username):
                node = self.client.get(f"/api/v1/files/{self.file.uuid}")
                self.assertEqual(node.json()["permission"], permission)
                self.assertEqual(self.client.get(self.links_url).status_code, answer)

    def test_the_owners_link_is_unknown_to_them(self):
        for user in (self.member, self.sharee):
            self.client.force_authenticate(user=user)
            for method in ("get", "delete"):
                with self.subTest(user=user.username, method=method):
                    call = getattr(self.client, method)
                    hidden = call(f"/api/v1/files/share-links/{self.link.uuid}")
                    absent = call(f"/api/v1/files/share-links/{uuid.uuid4()}")
                    self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)
                    self.assertEqual(
                        (hidden.status_code, hidden.content),
                        (absent.status_code, absent.content),
                    )
        self.assertTrue(FileShareLink.objects.filter(pk=self.link.pk).exists())

    def test_the_owner_lists_and_revokes_it(self):
        self.client.force_authenticate(user=self.owner)
        listed = self.client.get(self.links_url)
        self.assertEqual([row["uuid"] for row in listed.json()], [str(self.link.uuid)])
        revoked = self.client.delete(f"/api/v1/files/share-links/{self.link.uuid}")
        self.assertEqual(revoked.status_code, status.HTTP_204_NO_CONTENT)


class PublicShareLinkAPITests(APITestCase):
    """Tests for the public (unauthenticated) share link endpoints."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner", email="owner@example.com", password="pass123"
        )
        self.file = File.objects.create(
            owner=self.user,
            name="test.txt",
            node_type=File.NodeType.FILE,
            mime_type="text/plain",
            type="txt",
            category="text",
        )
        self.file.content = ContentFile(b"Hello World", name="test.txt")
        self.file.size = 11
        self.file.save()
        self.link = FileShareLink.objects.create(
            file=self.file,
            created_by=self.user,
        )

    def test_get_metadata(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["name"], "test.txt")
        self.assertEqual(resp.data["mime_type"], "text/plain")
        self.assertEqual(resp.data["size"], 11)
        self.assertFalse(resp.data["has_password"])
        self.assertEqual(
            set(resp.data),
            {
                "node_type",
                "name",
                "mode",
                "allows_read",
                "allows_upload",
                "has_password",
                "expires_at",
                "created_by_name",
                "max_file_bytes",
                "mime_type",
                "size",
                "category",
                "is_viewable",
            },
        )
        self.assertEqual(resp.data["node_type"], "file")
        self.assertIsNone(resp.data["max_file_bytes"])
        self.assertTrue(resp.data["is_viewable"])

    def test_every_refusal_of_a_public_route_has_a_body(self):
        token = self.link.token
        unknown = "/api/v1/files/shared/invalid-token-xxx"
        refusals = [
            (self.client.get(unknown), 404),
            (self.client.get(f"{unknown}/content"), 404),
            (self.client.get(f"{unknown}/download"), 404),
            (self.client.get(f"{unknown}/thumbnail"), 404),
            (self.client.post(f"{unknown}/verify", {"password": "x"}), 404),
            (self.client.get(f"/api/v1/files/shared/{token}/thumbnail"), 404),
            (
                self.client.post(
                    f"/api/v1/files/shared/{token}/verify", {"password": "x"}
                ),
                400,
            ),
        ]
        self.link.expires_at = timezone.now() - timedelta(hours=1)
        self.link.save()
        refusals += [
            (self.client.get(f"/api/v1/files/shared/{token}"), 410),
            (self.client.get(f"/api/v1/files/shared/{token}/content"), 410),
        ]
        for response, expected in refusals:
            with self.subTest(path=response.request["PATH_INFO"], status=expected):
                self.assertEqual(response.status_code, expected)
                self.assertIsInstance(response.json()["detail"], str)

    def test_a_thumbnail_size_out_of_the_list_is_refused_under_its_name(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.link.token}/thumbnail", {"size": 3}
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("size", resp.json())

    def test_get_metadata_invalid_token(self):
        resp = self.client.get("/api/v1/files/shared/invalid-token-xxx")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_get_metadata_expired_link(self):
        self.link.expires_at = timezone.now() - timedelta(hours=1)
        self.link.save()
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}")
        self.assertEqual(resp.status_code, status.HTTP_410_GONE)

    def test_get_metadata_soft_deleted_file(self):
        trash.trash_subtree(self.file)
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_verify_password_correct(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        resp = self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "secret123"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(resp.content, b"")
        (cookie,) = resp.cookies.values()
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")

    def test_verify_password_incorrect(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        resp = self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "wrongpass"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_verify_no_password_set(self):
        resp = self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "anything"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_content_no_password(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn(b"Hello World", b"".join(resp.streaming_content))

    def test_get_content_increments_view_count(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        b"".join(resp.streaming_content)
        self.link.refresh_from_db()
        self.assertEqual(self.link.view_count, 1)
        self.assertIsNotNone(self.link.last_accessed_at)

    def test_get_content_password_required(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_get_content_once_the_password_was_given(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "secret123"},
            format="json",
        )
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        b"".join(resp.streaming_content)

    def test_an_access_token_in_the_query_string_unlocks_nothing(self):
        from django.contrib.auth.hashers import make_password

        from workspace.files.services.public_links import _ACCESS_SIGNER

        self.link.password = make_password("secret123")
        self.link.save()
        signed = _ACCESS_SIGNER.sign(self.link.token)

        content = self.client.get(
            f"/api/v1/files/shared/{self.link.token}/content?access_token={signed}"
        )
        page = self.client.get(f"/files/shared/{self.link.token}?access_token={signed}")

        self.assertEqual(content.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(page.context["needs_password"])

    def test_the_unlocked_page_puts_no_access_token_in_its_links(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "secret123"},
            format="json",
        )
        (cookie,) = self.client.cookies.values()

        page = self.client.get(f"/files/shared/{self.link.token}")

        self.assertFalse(page.context["needs_password"])
        self.assertNotIn(cookie.value, page.content.decode())
        self.assertNotIn("access_token", page.content.decode())

    def test_a_cookie_of_another_link_unlocks_nothing(self):
        from django.contrib.auth.hashers import make_password

        from workspace.files.services.public_links import (
            _ACCESS_SIGNER,
            _access_cookie,
        )

        self.link.password = make_password("secret123")
        self.link.save()
        other = FileShareLink.objects.create(
            file=self.link.file, created_by=self.link.created_by
        )
        self.client.cookies[_access_cookie(self.link)] = _ACCESS_SIGNER.sign(
            other.token
        )

        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")

        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_download_file(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("attachment", resp.get("Content-Disposition", ""))
        b"".join(resp.streaming_content)

    def test_download_increments_view_count(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/download")
        b"".join(resp.streaming_content)
        self.link.refresh_from_db()
        self.assertEqual(self.link.view_count, 1)

    def test_content_expired_link(self):
        self.link.expires_at = timezone.now() - timedelta(hours=1)
        self.link.save()
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_410_GONE)

    def test_verify_rate_limited(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()
        for _ in range(5):
            self.client.post(
                f"/api/v1/files/shared/{self.link.token}/verify",
                {"password": "wrong"},
                format="json",
            )
        resp = self.client.post(
            f"/api/v1/files/shared/{self.link.token}/verify",
            {"password": "wrong"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_a_right_password_uses_up_no_try(self):
        from django.contrib.auth.hashers import make_password

        self.link.password = make_password("secret123")
        self.link.save()

        def verify(password):
            return self.client.post(
                f"/api/v1/files/shared/{self.link.token}/verify",
                {"password": password},
                format="json",
            ).status_code

        for _ in range(4):
            self.assertEqual(verify("wrong"), status.HTTP_403_FORBIDDEN)
        for _ in range(6):
            self.assertEqual(verify("secret123"), status.HTTP_204_NO_CONTENT)
        # The wrong ones before them still count.
        self.assertEqual(verify("wrong"), status.HTTP_403_FORBIDDEN)
        self.assertEqual(verify("secret123"), status.HTTP_429_TOO_MANY_REQUESTS)


class PublicShareLinkRangeTests(APITestCase):
    """Range support on the binary content / download share-link endpoints."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="range-owner",
            email="range@example.com",
            password="p",
        )
        self.payload = bytes(i % 256 for i in range(1024))
        self.file = File.objects.create(
            owner=self.user,
            name="clip.mp4",
            node_type=File.NodeType.FILE,
            mime_type="video/mp4",
        )
        self.file.content = ContentFile(self.payload, name="clip.mp4")
        self.file.size = len(self.payload)
        self.file.save()
        self.link = FileShareLink.objects.create(
            file=self.file,
            created_by=self.user,
        )

    def _consume(self, resp):
        if hasattr(resp, "streaming_content"):
            return b"".join(resp.streaming_content)
        return resp.content

    def test_content_advertises_accept_ranges(self):
        resp = self.client.get(f"/api/v1/files/shared/{self.link.token}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp["Accept-Ranges"], "bytes")
        self._consume(resp)

    def test_content_range_returns_206_slice(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.link.token}/content",
            HTTP_RANGE="bytes=100-199",
        )
        self.assertEqual(resp.status_code, status.HTTP_206_PARTIAL_CONTENT)
        self.assertEqual(resp["Content-Range"], "bytes 100-199/1024")
        self.assertEqual(self._consume(resp), self.payload[100:200])

    def test_download_range_supports_resume(self):
        resp = self.client.get(
            f"/api/v1/files/shared/{self.link.token}/download",
            HTTP_RANGE="bytes=512-",
        )
        self.assertEqual(resp.status_code, status.HTTP_206_PARTIAL_CONTENT)
        self.assertEqual(resp["Content-Range"], "bytes 512-1023/1024")
        self.assertEqual(self._consume(resp), self.payload[512:])


class ShareLinkIntegrationTests(APITestCase):
    """End-to-end tests for the share link feature."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner", email="owner@example.com", password="pass123"
        )
        self.file = File.objects.create(
            owner=self.user,
            name="readme.md",
            node_type=File.NodeType.FILE,
            mime_type="text/markdown",
        )
        self.file.content = ContentFile(b"# Hello", name="readme.md")
        self.file.size = 7
        self.file.save()

    def test_full_flow_no_password(self):
        """Owner creates link -> external user views and downloads."""
        self.client.force_authenticate(user=self.user)
        # Create link
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        token = resp.data["token"]
        # External user (no auth)
        self.client.force_authenticate(user=None)
        # Get metadata
        resp = self.client.get(f"/api/v1/files/shared/{token}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["name"], "readme.md")
        # Get content
        resp = self.client.get(f"/api/v1/files/shared/{token}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        # Download
        resp = self.client.get(f"/api/v1/files/shared/{token}/download")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_full_flow_with_password(self):
        """Owner creates password-protected link -> external user verifies then views."""
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links",
            {"password": "mypass"},
            format="json",
        )
        token = resp.data["token"]
        self.client.force_authenticate(user=None)
        # Content blocked without password
        resp = self.client.get(f"/api/v1/files/shared/{token}/content")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        # Verify password
        resp = self.client.post(
            f"/api/v1/files/shared/{token}/verify",
            {"password": "mypass"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        # Content accessible once unlocked
        resp = self.client.get(f"/api/v1/files/shared/{token}/content")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_revoke_link_blocks_access(self):
        """Owner revokes link -> external user gets 404."""
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            f"/api/v1/files/{self.file.uuid}/share-links", {}, format="json"
        )
        token = resp.data["token"]
        link_uuid = resp.data["uuid"]
        # Revoke
        revoked = self.client.delete(f"/api/v1/files/share-links/{link_uuid}")
        self.assertEqual(revoked.status_code, status.HTTP_204_NO_CONTENT)
        # External user
        self.client.force_authenticate(user=None)
        resp = self.client.get(f"/api/v1/files/shared/{token}")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
