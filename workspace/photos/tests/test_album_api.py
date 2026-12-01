"""/api/v1/photos/albums: the album resource and the actions it offers."""

import uuid
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase

from workspace.files.models import File
from workspace.photos.models import Album, AlbumItem
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album

from .images import make_photo

User = get_user_model()

API = "/api/v1/photos/albums"

ALBUM_KEYS = {
    "uuid",
    "title",
    "description",
    "sort_mode",
    "owner",
    "group",
    "role",
    "allow_download",
    "item_count",
    "cover",
    "cover_url",
    "cover_sensitive_level",
    "url",
    "created_at",
    "updated_at",
}


def _at(*args):
    return datetime(*args, tzinfo=UTC)


class AlbumApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", password="p", first_name="Alice", last_name="Martin"
        )
        self.bob = User.objects.create_user(username="bob", password="p")
        self.client.force_login(self.user)
        self.a = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        self.b = make_photo(self.user, "b.jpg", _at(2024, 7, 15))
        self.c = make_photo(self.user, "c.jpg", _at(2024, 7, 16))

    def tearDown(self):
        cache.clear()

    def _order(self, album):
        return list(
            AlbumItem.objects.filter(album=album)
            .order_by("position", "file_id")
            .values_list("file_id", flat=True)
        )


class AlbumListCreateTests(AlbumApiTestCase):
    def test_login_required(self):
        self.client.logout()

        self.assertIn(self.client.get(API).status_code, (401, 403))

    def test_list_the_albums_the_user_can_open_by_title(self):
        create_album(self.user, "zoo", files=[self.a])
        create_album(self.user, "Beach")
        create_album(self.bob, "Bob's")

        response = self.client.get(API)

        data = response.json()
        self.assertEqual([a["title"] for a in data], ["Beach", "zoo"])
        zoo = data[1]
        self.assertEqual(zoo["item_count"], 1)
        self.assertEqual(zoo["cover"], {"uuid": str(self.a.uuid)})
        self.assertEqual(zoo["url"], f"/photos/albums/{zoo['uuid']}")
        self.assertEqual(zoo["sort_mode"], "capture_date")

    def test_the_list_is_not_paged(self):
        for n in range(3):
            create_album(self.user, f"Album {n}")

        response = self.client.get(API, {"limit": 1})

        self.assertEqual(len(response.json()), 3)
        self.assertNotIn("X-Has-More", response)

    def test_an_album_always_carries_the_same_keys(self):
        create_album(self.user, "Empty")
        full = create_album(self.user, "Full", description="Sea", files=[self.a])
        File.objects.filter(pk=self.a.pk).update(has_thumbnail=True)

        empty, filled = self.client.get(API).json()

        self.assertEqual(set(empty), ALBUM_KEYS)
        self.assertEqual(set(filled), ALBUM_KEYS)
        self.assertEqual(
            (empty["cover"], empty["cover_url"], empty["group"], empty["description"]),
            (None, None, None, ""),
        )
        self.assertEqual(empty["item_count"], 0)
        self.assertEqual(empty["cover_sensitive_level"], 0)
        self.assertEqual(
            filled["owner"],
            {
                "id": self.user.pk,
                "username": "alice",
                "first_name": "Alice",
                "last_name": "Martin",
                "avatar_url": f"/api/v1/users/{self.user.pk}/avatar",
            },
        )
        self.assertEqual(filled["role"], "owner")
        self.assertEqual(
            filled["cover_url"], f"{API}/{full.uuid}/items/{self.a.uuid}/thumbnail"
        )
        self.assertTrue(filled["created_at"].endswith("Z"))
        self.assertTrue(filled["updated_at"].endswith("Z"))

    def test_create_answers_the_album_as_a_read_does(self):
        response = self.client.post(
            API,
            {"title": "  Summer 2024 ", "description": "Sea"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        album = Album.objects.get(uuid=response.json()["uuid"])
        self.assertEqual((album.title, album.description), ("Summer 2024", "Sea"))
        self.assertEqual(album.owner, self.user)
        self.assertEqual(response.json(), self.client.get(f"{API}/{album.pk}").json())
        self.assertEqual(response.json()["item_count"], 0)

    def test_create_with_the_download_setting(self):
        response = self.client.post(
            API,
            {"title": "Private", "allow_download": False},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.json()["allow_download"])
        self.assertFalse(Album.objects.get(uuid=response.json()["uuid"]).allow_download)

    def test_create_sorted_by_hand(self):
        response = self.client.post(
            API,
            {"title": "Mine", "sort_mode": "manual"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["sort_mode"], "manual")

    def test_create_needs_a_title(self):
        for body in ({"title": " "}, {}):
            response = self.client.post(API, body, content_type="application/json")

            self.assertEqual(response.status_code, 400, body)
            self.assertIn("title", response.json())
        self.assertFalse(Album.objects.exists())

    def test_create_refuses_a_cover(self):
        response = self.client.post(
            API,
            {"title": "X", "cover": str(self.a.uuid)},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("cover", response.json())
        self.assertFalse(Album.objects.exists())

    def test_create_takes_the_null_cover_a_read_album_carries(self):
        # What a client sends back when it creates from an album it read.
        response = self.client.post(
            API, {"title": "X", "cover": None}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["cover"])
        self.assertIsNone(Album.objects.get().cover_id)


class AlbumDetailTests(AlbumApiTestCase):
    def setUp(self):
        super().setUp()
        self.album = create_album(self.user, "Summer", files=[self.a, self.b])

    def _url(self, album=None):
        return f"{API}/{(album or self.album).uuid}"

    def _patch(self, data, album=None):
        return self.client.patch(
            self._url(album), data, content_type="application/json"
        )

    def test_someone_elses_album_is_not_found(self):
        bobs = create_album(self.bob, "Bob's", files=[])

        self.assertEqual(self.client.get(self._url(bobs)).status_code, 404)
        self.assertEqual(self._patch({"title": "Mine"}, bobs).status_code, 404)
        self.assertEqual(self.client.delete(self._url(bobs)).status_code, 404)
        bobs.refresh_from_db()
        self.assertEqual(bobs.title, "Bob's")

    def test_someone_elses_album_answers_like_an_unknown_one(self):
        bobs = create_album(self.bob, "Bob's")

        for method, body in (
            ("get", None),
            ("patch", {"title": "X"}),
            ("delete", None),
        ):
            with self.subTest(method=method):
                call = getattr(self.client, method)
                kwargs = {"content_type": "application/json"} if body else {}
                hidden = call(self._url(bobs), body, **kwargs)
                absent = call(f"{API}/{uuid.uuid4()}", body, **kwargs)

                self.assertEqual(
                    (hidden.status_code, hidden.content),
                    (absent.status_code, absent.content),
                )
                self.assertEqual(hidden.status_code, 404)
                self.assertIn("detail", hidden.json())

    def test_a_group_album_opens_for_the_groups_members(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        album = Album.objects.create(owner=self.bob, group=family, title="Family")

        response = self.client.get(self._url(album))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["group"], {"id": family.pk, "name": "Family"})
        self.assertEqual(response.json()["role"], "owner")

    def test_rename_describe_and_sort(self):
        response = self._patch(
            {"title": "Winter", "description": "Snow", "sort_mode": "manual"}
        )

        self.assertEqual(response.status_code, 200)
        self.album.refresh_from_db()
        self.assertEqual(
            (self.album.title, self.album.description, self.album.sort_mode),
            ("Winter", "Snow", "manual"),
        )
        self.assertEqual(response.json(), self.client.get(self._url()).json())

    def test_an_update_leaves_the_other_fields_alone(self):
        self.album.description = "Sea"
        self.album.save(update_fields=["description"])

        self._patch({"title": "Winter"})

        self.album.refresh_from_db()
        self.assertEqual((self.album.title, self.album.description), ("Winter", "Sea"))

    def test_put_is_not_offered(self):
        response = self.client.put(
            self._url(), {"title": "Winter"}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 405)

    def test_an_unknown_sort_mode_is_refused(self):
        response = self._patch({"sort_mode": "random"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("sort_mode", response.json())

    def test_cover_must_be_a_photo_of_the_album(self):
        response = self._patch({"cover": str(self.c.uuid)})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"cover": ["The cover must be a photo of the album."]}
        )

        response = self._patch({"cover": str(self.b.uuid)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cover"], {"uuid": str(self.b.uuid)})
        self.album.refresh_from_db()
        self.assertEqual(self.album.cover, self.b)

    def test_a_cover_out_of_sight_is_refused_like_one_the_album_does_not_hold(self):
        File.objects.filter(pk=self.b.pk).update(deleted_at=_at(2024, 8, 1))

        hidden = self._patch({"cover": str(self.b.uuid)})
        absent = self._patch({"cover": str(uuid.uuid4())})

        self.assertEqual(
            (hidden.status_code, hidden.content), (absent.status_code, absent.content)
        )
        self.assertEqual(hidden.status_code, 400)

    def test_clearing_the_cover_falls_back(self):
        self.album.cover = self.a
        self.album.save(update_fields=["cover"])

        response = self._patch({"cover": None})

        self.assertIsNone(Album.objects.get(pk=self.album.pk).cover)
        # The fallback is the last added item.
        self.assertEqual(response.json()["cover"], {"uuid": str(self.b.uuid)})

    def test_a_malformed_cover_is_refused(self):
        response = self._patch({"cover": "nope"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("cover", response.json())

    def test_a_field_whose_action_the_caller_lacks_is_refused(self):
        share_album(
            self.album, role="contributor", acting_user=self.user, user=self.bob
        )
        self.client.force_login(self.bob)

        for body in (
            {"title": "Mine"},
            {"description": "Mine"},
            {"sort_mode": "manual"},
            {"cover": str(self.a.uuid)},
            {"allow_download": False},
        ):
            response = self._patch(body)

            self.assertEqual(response.status_code, 403, body)
            self.assertIn("detail", response.json())
        self.album.refresh_from_db()
        self.assertEqual(
            (self.album.title, self.album.sort_mode, self.album.cover_id),
            ("Summer", "capture_date", None),
        )

    def test_delete_keeps_the_photos(self):
        response = self.client.delete(self._url())

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(Album.objects.filter(pk=self.album.pk).exists())
        self.assertFalse(AlbumItem.objects.exists())
        self.a.refresh_from_db()
        self.assertIsNone(self.a.deleted_at)


class AlbumActionsApiTests(AlbumApiTestCase):
    URL = f"{API}/available-actions"

    def _actions(self, uuids):
        return self.client.post(
            self.URL, {"uuids": uuids}, content_type="application/json"
        )

    def test_every_uuid_gets_a_key_and_an_unreachable_one_an_empty_list(self):
        mine = create_album(self.user, "Mine")
        bobs = create_album(self.bob, "Bob's")
        nothing = "00000000-0000-4000-8000-000000000000"

        response = self._actions([str(mine.uuid), str(bobs.uuid), nothing])

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data[str(bobs.uuid)], [])
        self.assertEqual(data[nothing], [])
        self.assertEqual(
            [a["id"] for a in data[str(mine.uuid)]],
            [
                "rename",
                "edit_description",
                "change_sort",
                "add_items",
                "remove_items",
                "set_cover",
                "share",
                "download",
                "delete",
            ],
        )

    def test_a_member_by_name_is_offered_to_leave(self):
        album = create_album(self.bob, "Bob's")
        share_album(album, role="viewer", acting_user=self.bob, user=self.user)

        data = self._actions([str(album.uuid)]).json()

        self.assertEqual(
            [a["id"] for a in data[str(album.uuid)]], ["download", "leave"]
        )

    def test_reorder_and_the_sort_label_follow_the_sort_mode(self):
        album = create_album(self.user, "Mine", sort_mode=Album.SortMode.MANUAL)

        actions = {
            a["id"]: a for a in self._actions([str(album.uuid)]).json()[str(album.uuid)]
        }

        self.assertIn("reorder", actions)
        self.assertEqual(actions["change_sort"]["label"], "Sort by capture date")

    def test_malformed_batches(self):
        twice = str(uuid.uuid4())
        for body in (
            {},
            {"uuids": []},
            {"uuids": ["nope"]},
            {"uuids": [twice, twice]},
            {"uuids": [str(uuid.uuid4()) for _ in range(1001)]},
        ):
            response = self.client.post(self.URL, body, content_type="application/json")

            self.assertEqual(response.status_code, 400, str(body)[:60])
            self.assertIn("uuids", response.json())
