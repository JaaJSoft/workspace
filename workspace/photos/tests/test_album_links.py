"""Public album links: managing them, and what a token reaches."""

import io
import json
import re
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client, RequestFactory, TestCase
from django.utils import timezone
from django.utils.html import escapejs

from workspace.files.models import File
from workspace.files.services.sharing import share_file
from workspace.files.services.thumbnails.generation import get_thumbnail_path
from workspace.photos.models import Album, AlbumLink, AlbumShare
from workspace.photos.services.album_links import (
    SIGNER,
    _access_cookie,
    has_access,
)
from workspace.photos.services.album_sharing import create_link, share_album
from workspace.photos.services.albums import add_items, create_album

from .images import make_photo

User = get_user_model()

API = "/api/v1/photos/albums"
PUBLIC = "/api/v1/photos/albums/shared"
LINK_KEYS = {
    "uuid",
    "url",
    "has_password",
    "expires_at",
    "allow_download",
    "view_count",
    "last_accessed_at",
    "created_at",
}


def _at(day):
    return datetime(2024, 7, day, 12, tzinfo=UTC)


def _cookie_request(link, signed_for):
    """A request carrying *link*'s access cookie, signed for *signed_for*."""
    request = RequestFactory().get("/")
    request.COOKIES[_access_cookie(link)] = SIGNER.sign(signed_for.token)
    return request


def unlock(client, link):
    """What the right password leaves in *client*'s cookie jar."""
    client.cookies[_access_cookie(link)] = SIGNER.sign(link.token)


def with_thumbnail(file_obj):
    default_storage.save(get_thumbnail_path(file_obj.uuid), ContentFile(b"webp"))
    File.objects.filter(pk=file_obj.pk).update(has_thumbnail=True)
    file_obj.refresh_from_db()
    return file_obj


class LinkTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="owner", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        self.photos = [
            with_thumbnail(make_photo(self.owner, f"day{day}.jpg", _at(day)))
            for day in (14, 15, 16)
        ]
        self.album = create_album(self.owner, "Trip", files=self.photos)

    def tearDown(self):
        cache.clear()


class LinkManagementApiTests(LinkTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.url = f"{API}/{self.album.uuid}/links"

    def test_create_list_and_revoke(self):
        response = self.client.post(
            self.url,
            {"password": "s3cret", "allow_download": True},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        data = response.json()
        link = AlbumLink.objects.get()
        self.assertEqual(set(data), LINK_KEYS)
        self.assertEqual(data["uuid"], str(link.uuid))
        self.assertEqual(data["url"], f"/photos/shared/{link.token}")
        self.assertTrue(data["has_password"])
        self.assertTrue(data["allow_download"])
        self.assertEqual((data["view_count"], data["last_accessed_at"]), (0, None))
        self.assertNotEqual(link.password, "s3cret")
        self.assertEqual(self.client.get(self.url).json(), [data])

        revoked = self.client.delete(f"{API}/links/{link.uuid}")
        self.assertEqual((revoked.status_code, revoked.content), (204, b""))
        self.assertFalse(AlbumLink.objects.exists())
        self.assertEqual(
            self.client.delete(f"{API}/links/{link.uuid}").status_code, 404
        )

    def test_the_list_is_not_paged_and_newest_first(self):
        first = create_link(self.album, acting_user=self.owner)
        second = create_link(self.album, acting_user=self.owner)

        response = self.client.get(self.url, {"limit": 1})

        self.assertEqual(
            [link["uuid"] for link in response.json()],
            [str(second.uuid), str(first.uuid)],
        )
        self.assertNotIn("X-Has-More", response)
        self.assertIn("no-store", response["Cache-Control"])

    def test_links_do_not_download_unless_asked(self):
        data = self.client.post(self.url, {}, content_type="application/json").json()

        self.assertFalse(data["allow_download"])
        self.assertFalse(data["has_password"])
        self.assertIsNone(data["expires_at"])

    def test_an_expiry_in_the_past_is_refused(self):
        past = (timezone.now() - timedelta(days=1)).isoformat()

        response = self.client.post(
            self.url, {"expires_at": past}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("expires_at", response.json())
        self.assertFalse(AlbumLink.objects.exists())

    def test_an_expiry_ahead_is_kept_and_read_back_in_utc(self):
        ahead = timezone.now() + timedelta(days=7)

        response = self.client.post(
            self.url, {"expires_at": ahead.isoformat()}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["expires_at"].endswith("Z"))
        self.assertEqual(AlbumLink.objects.get().expires_at, ahead)

    def test_a_contributor_cannot_manage_links(self):
        share_album(
            self.album,
            role=AlbumShare.Role.CONTRIBUTOR,
            acting_user=self.owner,
            user=self.bob,
        )
        link = create_link(self.album, acting_user=self.owner)
        self.client.force_login(self.bob)

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.client.post(self.url, {}, content_type="application/json").status_code,
            403,
        )
        self.assertEqual(
            self.client.delete(f"{API}/links/{link.uuid}").status_code, 403
        )
        self.assertTrue(AlbumLink.objects.filter(pk=link.pk).exists())

    def test_a_link_of_an_album_out_of_reach_answers_like_an_unknown_one(self):
        theirs = create_album(self.bob, "Bob's")
        link = create_link(theirs, acting_user=self.bob)

        hidden = self.client.delete(f"{API}/links/{link.uuid}")
        absent = self.client.delete(f"{API}/links/{uuid.uuid4()}")

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertTrue(AlbumLink.objects.filter(pk=link.pk).exists())

    def test_the_links_of_an_album_out_of_reach_are_not_found(self):
        theirs = create_album(self.bob, "Bob's")

        self.assertEqual(self.client.get(f"{API}/{theirs.uuid}/links").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"{API}/{theirs.uuid}/links", {}, content_type="application/json"
            ).status_code,
            404,
        )


class PublicLinkApiTests(LinkTestCase):
    def setUp(self):
        super().setUp()
        self.link = create_link(self.album, acting_user=self.owner)

    def url(self, file_obj, what, link=None, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{PUBLIC}/{(link or self.link).token}/items/{file_obj.uuid}/{what}" + (
            f"?{query}" if query else ""
        )

    def test_a_visitor_sees_thumbnails_and_photos(self):
        thumbnail = self.client.get(self.url(self.photos[0], "thumbnail"))
        content = self.client.get(self.url(self.photos[0], "content"))

        self.assertEqual(thumbnail.status_code, 200)
        self.assertIn("public", thumbnail["Cache-Control"])
        self.assertEqual(content.status_code, 200)

    def test_a_visitor_gets_the_thumbnail_size_asked_for(self):
        default_storage.save(
            get_thumbnail_path(self.photos[0].uuid, 128), ContentFile(b"small")
        )

        small = self.client.get(self.url(self.photos[0], "thumbnail", size=128))
        unknown = self.client.get(self.url(self.photos[0], "thumbnail", size=300))

        self.assertEqual(small.status_code, 200)
        self.assertEqual(b"".join(small.streaming_content), b"small")
        self.assertEqual(unknown.status_code, 400)

    def test_downloads_follow_the_link_setting(self):
        self.assertEqual(
            self.client.get(self.url(self.photos[0], "download")).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"{PUBLIC}/{self.link.token}/download").status_code, 403
        )

        self.link.allow_download = True
        self.link.save(update_fields=["allow_download"])

        self.assertEqual(
            self.client.get(self.url(self.photos[0], "download")).status_code, 200
        )
        archive = self.client.get(f"{PUBLIC}/{self.link.token}/download")
        names = zipfile.ZipFile(
            io.BytesIO(b"".join(archive.streaming_content))
        ).namelist()
        self.assertEqual(sorted(names), ["day14.jpg", "day15.jpg", "day16.jpg"])

    def test_an_unknown_token(self):
        self.assertEqual(
            self.client.get(
                f"{PUBLIC}/nope/files/{self.photos[0].uuid}/content"
            ).status_code,
            404,
        )

    def test_an_expired_link(self):
        AlbumLink.objects.filter(pk=self.link.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )

        self.assertEqual(
            self.client.get(self.url(self.photos[0], "content")).status_code, 410
        )
        self.assertEqual(
            self.client.post(
                f"{PUBLIC}/{self.link.token}/verify", {"password": "x"}
            ).status_code,
            410,
        )

    def test_a_revoked_link(self):
        self.link.delete()

        self.assertEqual(
            self.client.get(self.url(self.photos[0], "thumbnail")).status_code, 404
        )


class PublicLinkIdorTests(LinkTestCase):
    """A token reaches the album's items, and nothing else."""

    def setUp(self):
        super().setUp()
        self.link = create_link(self.album, acting_user=self.owner, allow_download=True)

    def get(self, file_obj, what):
        return self.client.get(
            f"{PUBLIC}/{self.link.token}/items/{file_obj.uuid}/{what}"
        )

    def test_the_owners_photo_outside_the_album(self):
        private = with_thumbnail(make_photo(self.owner, "private.jpg", _at(20)))
        for what in ("thumbnail", "content", "download"):
            with self.subTest(what=what):
                self.assertEqual(self.get(private, what).status_code, 404)

    def test_a_photo_of_another_album_of_the_same_owner(self):
        other = create_album(self.owner, "Other")
        secret = make_photo(self.owner, "secret.jpg", _at(21))
        add_items(other, [secret], added_by=self.owner)

        self.assertEqual(self.get(secret, "content").status_code, 404)

    def test_an_item_shared_with_the_owner_alone(self):
        stranger = User.objects.create_user(username="stranger", password="p")
        theirs = make_photo(stranger, "theirs.jpg", _at(22))
        share_file(
            theirs, target_user=self.owner, permission="ro", acting_user=stranger
        )
        add_items(self.album, [theirs], added_by=self.owner)

        self.assertEqual(self.get(theirs, "content").status_code, 404)
        archive = self.client.get(f"{PUBLIC}/{self.link.token}/download")
        names = zipfile.ZipFile(
            io.BytesIO(b"".join(archive.streaming_content))
        ).namelist()
        self.assertNotIn("theirs.jpg", names)

    def test_a_trashed_photo(self):
        File.objects.filter(pk=self.photos[0].pk).update(deleted_at=timezone.now())

        self.assertEqual(self.get(self.photos[0], "content").status_code, 404)


class PublicLinkPasswordTests(LinkTestCase):
    def setUp(self):
        super().setUp()
        self.link = create_link(self.album, acting_user=self.owner, password="s3cret")
        self.content_url = (
            f"{PUBLIC}/{self.link.token}/items/{self.photos[0].uuid}/content"
        )

    def verify(self, password):
        return self.client.post(
            f"{PUBLIC}/{self.link.token}/verify",
            {"password": password},
            content_type="application/json",
        )

    def test_the_right_password_unlocks_the_link(self):
        self.assertEqual(self.client.get(self.content_url).status_code, 403)
        self.assertEqual(self.verify("wrong").status_code, 403)

        response = self.verify("s3cret")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        (cookie,) = response.cookies.values()
        self.assertTrue(cookie["httponly"])
        self.assertEqual(self.client.get(self.content_url).status_code, 200)

    def test_an_unlocked_thumbnail_stays_out_of_shared_caches(self):
        self.verify("s3cret")
        url = f"{PUBLIC}/{self.link.token}/items/{self.photos[0].uuid}/thumbnail"

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertNotIn("public", response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])

    def test_an_access_token_in_the_query_string_opens_nothing(self):
        token = SIGNER.sign(self.link.token)

        response = self.client.get(f"{self.content_url}?access_token={token}")

        self.assertEqual(response.status_code, 403)

    def test_a_token_of_another_link_opens_nothing(self):
        other = create_link(self.album, acting_user=self.owner, password="other")
        garbage = RequestFactory().get("/")
        garbage.COOKIES[_access_cookie(self.link)] = "garbage"

        self.assertFalse(has_access(self.link, _cookie_request(self.link, other)))
        self.assertFalse(has_access(self.link, garbage))
        self.assertTrue(has_access(self.link, _cookie_request(self.link, self.link)))

    def test_a_stale_token_opens_nothing(self):
        request = _cookie_request(self.link, self.link)

        with self.settings():
            from unittest.mock import patch

            later = timezone.now() + timedelta(hours=2)
            with patch("django.core.signing.time.time", return_value=later.timestamp()):
                self.assertFalse(has_access(self.link, request))

    def test_verify_is_rate_limited(self):
        for _ in range(5):
            self.assertEqual(self.verify("wrong").status_code, 403)

        self.assertEqual(self.verify("s3cret").status_code, 429)

    def test_a_right_password_uses_up_no_try(self):
        for _ in range(6):
            self.assertEqual(self.verify("s3cret").status_code, 204)

    def test_a_link_without_password_has_nothing_to_verify(self):
        open_link = create_link(self.album, acting_user=self.owner)

        response = self.client.post(
            f"{PUBLIC}/{open_link.token}/verify", {"password": "x"}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post(f"{PUBLIC}/nope/verify").status_code, 404)


class PublicPageTests(LinkTestCase):
    def setUp(self):
        super().setUp()
        self.link = create_link(self.album, acting_user=self.owner)
        self.page = f"/photos/shared/{self.link.token}"

    def test_the_grid_without_an_account(self):
        response = self.client.get(self.page)

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Trip", html)
        self.assertIn("3 photos", html)
        for photo in self.photos:
            self.assertIn(
                f"{PUBLIC}/{self.link.token}/items/{photo.uuid}/thumbnail", html
            )
        self.assertNotIn("Download all", html)
        self.link.refresh_from_db()
        self.assertEqual(self.link.view_count, 1)
        self.assertIsNotNone(self.link.last_accessed_at)

    def test_download_all_when_allowed(self):
        self.link.allow_download = True
        self.link.save(update_fields=["allow_download"])

        html = self.client.get(self.page).content.decode()

        self.assertIn(f"{PUBLIC}/{self.link.token}/download", html)

    def test_a_photo_in_the_viewer_between_its_neighbours(self):
        middle = self.photos[1]

        response = self.client.get(f"{self.page}?photo={middle.uuid}")

        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            escapejs(f"{PUBLIC}/{self.link.token}/items/{middle.uuid}/content"), html
        )
        self.assertIn(f"photo={self.photos[2].uuid}", html)
        self.assertIn(f"photo={self.photos[0].uuid}", html)
        self.assertIn("2 / 3", html)

    def test_the_viewer_follows_the_grid_between_photos_of_one_instant(self):
        # Built first and written last, as two overlapping uploads can be:
        # the order of the uuids and that of the upload dates disagree.
        twins = [make_photo(self.owner, f"twin{i}.jpg", _at(25)) for i in range(2)]
        undated = [make_photo(self.owner, f"undated{i}.jpg", None) for i in range(2)]
        now = timezone.now()
        for pair in (twins, undated):
            for age, photo in enumerate(pair):
                File.objects.filter(pk=photo.pk).update(
                    created_at=now - timedelta(hours=age)
                )
        add_items(self.album, [*twins, *undated], added_by=self.owner)
        entries = self.client.get(self.page).context["entries"]
        grid = [
            photo.uuid
            for entry in entries
            for photo in entry.get("photos") or [entry.get("file")]
            if photo
        ]
        self.assertEqual(len(grid), 7)

        for position, shown in enumerate(grid, start=1):
            with self.subTest(position=position):
                photo = self.client.get(f"{self.page}?photo={shown}").context["photo"]
                self.assertEqual(
                    (photo["position"], photo["total"]), (position, len(grid))
                )

    def test_a_swap_renders_the_content_alone_and_is_not_counted(self):
        response = self.client.get(
            f"{self.page}?photo={self.photos[0].uuid}", HTTP_X_ALPINE_REQUEST="true"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("<html", response.content.decode())
        self.link.refresh_from_db()
        self.assertEqual(self.link.view_count, 0)

    def test_a_photo_outside_the_album_is_a_404(self):
        private = make_photo(self.owner, "private.jpg", _at(20))

        self.assertEqual(
            self.client.get(f"{self.page}?photo={private.uuid}").status_code, 404
        )
        self.assertEqual(self.client.get(f"{self.page}?photo=nope").status_code, 404)

    def test_a_manual_album_reads_in_its_own_order(self):
        Album.objects.filter(pk=self.album.pk).update(sort_mode=Album.SortMode.MANUAL)

        html = self.client.get(
            f"{self.page}?photo={self.photos[0].uuid}"
        ).content.decode()

        self.assertIn("1 / 3", html)
        self.assertIn(f"photo={self.photos[1].uuid}", html)

    def test_the_password_card(self):
        self.link.password = make_password("s3cret")
        self.link.save(update_fields=["password"])

        html = self.client.get(self.page).content.decode()

        self.assertIn("Protected link", html)
        self.assertIn(f"{PUBLIC}/{self.link.token}/verify", html)
        self.assertNotIn("/thumbnail", html)
        unlock(self.client, self.link)
        unlocked = self.client.get(self.page).content.decode()
        self.assertIn("/thumbnail", unlocked)
        self.assertNotIn("access_token", unlocked)

    def test_an_unlocked_page_is_never_stored(self):
        self.link.password = make_password("s3cret")
        self.link.save(update_fields=["password"])
        unlock(self.client, self.link)

        unlocked = self.client.get(self.page)

        self.assertIn("no-store", unlocked["Cache-Control"])
        self.assertIn("private", unlocked["Cache-Control"])

    def test_a_page_without_password_keeps_its_caching(self):
        response = self.client.get(self.page)

        self.assertNotIn("no-store", response.get("Cache-Control", ""))

    def test_an_expired_link(self):
        AlbumLink.objects.filter(pk=self.link.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )

        html = self.client.get(self.page).content.decode()

        self.assertIn("Link expired", html)
        self.assertNotIn("Trip", html)

    def test_an_unknown_link(self):
        self.assertEqual(self.client.get("/photos/shared/nope").status_code, 404)

    def test_the_next_page(self):
        self.link.password = make_password("s3cret")
        self.link.save(update_fields=["password"])
        unlock(self.client, self.link)
        more = [
            make_photo(self.owner, f"more{i}.jpg", _at(1) - timedelta(days=i + 1))
            for i in range(60)
        ]
        add_items(self.album, more, added_by=self.owner)

        html = self.client.get(self.page).content.decode()
        match = re.search(r"timelineSentinel\('([^']+)'\)", html)
        self.assertIsNotNone(match)
        # Written through |escapejs, as a JS string literal.
        next_url = json.loads(f'"{match.group(1)}"')
        self.assertNotIn("access_token", next_url)

        page = self.client.get(next_url)

        self.assertEqual(page.status_code, 200)
        self.assertIn("data-shared-photo", page.content.decode())
        self.assertNotIn("data-cursor", page.content.decode())

    def test_no_tile_says_when_its_photo_was_taken(self):
        # A tile's cursor is the instant its photo was taken, which the link
        # serves the photo without: the public grid has none, and with them
        # no span to read again.
        html = self.client.get(self.page).content.decode()

        self.assertEqual(html.count("data-shared-photo"), 3)
        self.assertNotIn("data-cursor", html)
        self.assertNotIn("data-span-url", html)
        self.assertNotIn("timeline_window.js", html)

    def test_a_span_is_not_read_through_the_link(self):
        owner = Client()
        owner.force_login(self.owner)
        mine = owner.get(f"/photos/albums/{self.album.uuid}").content.decode()
        cursors = re.findall(r'data-cursor="([^"]+)"', mine)
        self.assertEqual(len(cursors), 3)

        span = self.client.get(
            f"{self.page}/timeline", {"first": cursors[0], "last": cursors[1]}
        )

        # The ends of a span mean nothing there: a page asked without its cursor.
        self.assertEqual(span.status_code, 400)

    def test_the_next_page_wants_the_password_too(self):
        self.link.password = make_password("s3cret")
        self.link.save(update_fields=["password"])
        url = f"{self.page}/timeline?cursor=x"

        self.assertEqual(self.client.get(url).status_code, 404)
        unlock(self.client, self.link)
        self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(
            self.client.get("/photos/shared/nope/timeline").status_code, 404
        )
