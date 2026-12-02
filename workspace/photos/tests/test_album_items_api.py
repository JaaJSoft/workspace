"""/api/v1/photos/albums/{album_uuid}/items: what an album holds, as the
caller sees it, and the writes that fill, empty and order it."""

import uuid

from django.contrib.auth import get_user_model
from django.utils import timezone

from workspace.files.models import File, FileShare
from workspace.files.services.sharing import share_file
from workspace.photos.models import Album, AlbumItem, HiddenFile
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import add_items, create_album

from .images import make_photo, make_video
from .test_album_api import API, AlbumApiTestCase, _at

ITEM_KEYS = {
    "uuid",
    "name",
    "type",
    "taken_at",
    "width",
    "height",
    "sensitive_level",
    "added_by",
    "added_at",
    "thumbnail_url",
    "content_url",
    "download_url",
}

User = get_user_model()


def _answer(response):
    return response.status_code, response.content


class AlbumItemsTestCase(AlbumApiTestCase):
    sort_mode = Album.SortMode.CAPTURE_DATE

    def setUp(self):
        super().setUp()
        self.album = create_album(
            self.user, "Summer", sort_mode=self.sort_mode, files=[self.a]
        )

    def url(self, path="", album=None):
        return f"{API}/{(album or self.album).uuid}/items{path}"

    def post(self, path, data, album=None):
        return self.client.post(
            self.url(path, album), data, content_type="application/json"
        )

    def batch(self, action, files, album=None):
        return self.post(
            "/batch", {"action": action, "uuids": [str(f.pk) for f in files]}, album
        )

    def invite(self, role):
        """Bob joins the album with *role* and becomes the caller."""
        share_album(self.album, role=role, acting_user=self.user, user=self.bob)
        self.client.force_login(self.bob)

    def names(self, **query):
        response = self.client.get(self.url(), query)
        self.assertEqual(response.status_code, 200, response.content)
        return [item["name"] for item in response.json()]


class AlbumItemListTests(AlbumItemsTestCase):
    def test_the_most_recently_taken_first_and_undated_last(self):
        undated = make_photo(self.user, "undated.jpg", None)
        add_items(self.album, [undated, self.c, self.b], added_by=self.user)

        self.assertEqual(self.names(), ["c.jpg", "b.jpg", "a.jpg", "undated.jpg"])

    def test_an_album_sorted_by_hand_lists_in_its_own_order(self):
        add_items(self.album, [self.c, self.b], added_by=self.user)
        Album.objects.filter(pk=self.album.pk).update(sort_mode=Album.SortMode.MANUAL)

        self.assertEqual(self.names(), ["a.jpg", "c.jpg", "b.jpg"])

    def test_pages_with_limit_and_offset(self):
        add_items(self.album, [self.b, self.c], added_by=self.user)

        first = self.client.get(self.url(), {"limit": 2})
        last = self.client.get(self.url(), {"limit": 2, "offset": 2, "count": "true"})

        self.assertEqual([i["name"] for i in first.json()], ["c.jpg", "b.jpg"])
        self.assertEqual(first["X-Has-More"], "true")
        self.assertNotIn("X-Total-Count", first)
        self.assertEqual([i["name"] for i in last.json()], ["a.jpg"])
        self.assertEqual(last["X-Has-More"], "false")
        self.assertEqual(last["X-Total-Count"], "3")

    def test_an_unreadable_limit_is_refused(self):
        for limit in ("0", "1001", "many"):
            response = self.client.get(self.url(), {"limit": limit})

            self.assertEqual(response.status_code, 400, limit)
            self.assertIn("limit", response.json())

    def test_an_item_carries_every_key(self):
        clip = make_video(self.user, "clip.webm", _at(2024, 7, 20))
        add_items(self.album, [clip], added_by=self.bob)
        File.objects.filter(pk=self.a.pk).update(has_thumbnail=True)
        AlbumItem.objects.filter(file=self.a).update(added_by=None)

        video, photo = self.client.get(self.url()).json()

        self.assertEqual(set(video), ITEM_KEYS)
        self.assertEqual(set(photo), ITEM_KEYS)
        base = f"{API}/{self.album.uuid}/items"
        self.assertEqual(
            (photo["uuid"], photo["name"], photo["type"], photo["taken_at"]),
            (str(self.a.pk), "a.jpg", "photo", "2024-07-14T00:00:00Z"),
        )
        self.assertIsNone(photo["added_by"])
        self.assertEqual(photo["thumbnail_url"], f"{base}/{self.a.pk}/thumbnail")
        self.assertEqual(photo["content_url"], f"{base}/{self.a.pk}/content")
        self.assertEqual(photo["download_url"], f"{base}/{self.a.pk}/download")
        self.assertEqual(photo["sensitive_level"], 0)
        self.assertEqual(video["type"], "video")
        self.assertIsNone(video["thumbnail_url"])
        self.assertEqual(video["added_by"]["username"], "bob")
        self.assertEqual(
            set(video["added_by"]),
            {"id", "username", "first_name", "last_name", "avatar_url"},
        )
        self.assertTrue(video["added_at"].endswith("Z"))

    def test_an_item_out_of_sight_is_left_out(self):
        add_items(self.album, [self.b, self.c], added_by=self.user)
        File.objects.filter(pk=self.b.pk).update(deleted_at=timezone.now())
        HiddenFile.objects.create(owner=self.user, file=self.c)

        response = self.client.get(self.url(), {"count": "true"})

        self.assertEqual([i["name"] for i in response.json()], ["a.jpg"])
        self.assertEqual(response["X-Total-Count"], "1")

    def test_a_member_does_not_see_what_was_not_the_contributors_to_share(self):
        # Bob shared it with Alice alone: hers to see in her album, not to
        # pass on to Carol.
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 20))
        share_file(
            bobs,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )
        add_items(self.album, [bobs], added_by=self.user)
        carol = User.objects.create_user(username="carol", password="p")
        share_album(self.album, role="viewer", acting_user=self.user, user=carol)

        self.assertEqual(self.names(), ["bob.jpg", "a.jpg"])
        self.client.force_login(carol)
        self.assertEqual(self.names(), ["a.jpg"])

    def test_someone_elses_album_lists_like_an_unknown_one(self):
        bobs = create_album(self.bob, "Bob's", files=[])

        hidden = self.client.get(self.url(album=bobs))
        absent = self.client.get(f"{API}/{uuid.uuid4()}/items")

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(_answer(hidden), _answer(absent))


class AlbumItemPutTests(AlbumItemsTestCase):
    def put(self, file_obj, album=None):
        return self.client.put(self.url(f"/{file_obj.pk}", album))

    def test_puts_the_photo_at_the_end(self):
        response = self.put(self.c)

        self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self._order(self.album), [self.a.pk, self.c.pk])
        self.assertEqual(
            AlbumItem.objects.get(album=self.album, file=self.c).added_by, self.user
        )

    def test_putting_it_again_changes_nothing(self):
        self.put(self.c)
        self.put(self.b)
        before = list(AlbumItem.objects.values_list("file_id", "position", "added_at"))

        response = self.put(self.c)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            list(AlbumItem.objects.values_list("file_id", "position", "added_at")),
            before,
        )

    def test_a_photo_shared_with_the_user_can_be_added_and_stays_its_owners(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))
        share_file(
            bobs,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )

        response = self.put(bobs)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(AlbumItem.objects.filter(album=self.album, file=bobs).exists())
        bobs.refresh_from_db()
        self.assertEqual(bobs.owner, self.bob)

    def test_a_photo_out_of_reach_answers_like_an_unknown_one(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))

        hidden = self.put(bobs)
        absent = self.client.put(self.url(f"/{uuid.uuid4()}"))

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(_answer(hidden), _answer(absent))
        self.assertEqual(self._order(self.album), [self.a.pk])

    def test_a_file_that_is_no_photo_is_not_found(self):
        folder = File.objects.create(
            owner=self.user, name="Folder", node_type=File.NodeType.FOLDER
        )

        self.assertEqual(self.put(folder).status_code, 404)

    def test_someone_elses_album_is_not_found(self):
        bobs = create_album(self.bob, "Bob's")

        response = self.put(self.a, bobs)

        self.assertEqual(response.status_code, 404)
        self.assertFalse(AlbumItem.objects.filter(album=bobs).exists())

    def test_a_viewer_cannot_add(self):
        self.invite("viewer")
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 17))

        response = self.put(bobs)

        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.json())

    def test_a_contributor_adds_their_own_photos_alone(self):
        self.invite("contributor")
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 17))
        carol = User.objects.create_user(username="carol", password="p")
        carols = make_photo(carol, "carol.jpg", _at(2024, 7, 18))
        share_file(carols, target_user=self.bob, permission="ro", acting_user=carol)

        self.assertEqual(self.put(bobs).status_code, 204)
        self.assertEqual(self.put(carols).status_code, 404)
        self.assertEqual(AlbumItem.objects.get(file=bobs).added_by, self.bob)
        self.assertFalse(AlbumItem.objects.filter(file=carols).exists())


class AlbumItemDeleteTests(AlbumItemsTestCase):
    def setUp(self):
        super().setUp()
        add_items(self.album, [self.b], added_by=self.user)

    def delete(self, file_uuid):
        return self.client.delete(self.url(f"/{file_uuid}"))

    def test_takes_the_photo_out_and_keeps_the_file(self):
        response = self.delete(self.a.pk)

        self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self._order(self.album), [self.b.pk])
        self.assertTrue(File.objects.filter(pk=self.a.pk).exists())

    def test_taking_out_what_is_not_there_changes_nothing(self):
        self.delete(self.a.pk)

        for file_uuid in (self.a.pk, self.c.pk, uuid.uuid4()):
            self.assertEqual(_answer(self.delete(file_uuid)), (204, b""))
        self.assertEqual(self._order(self.album), [self.b.pk])

    def test_an_item_out_of_sight_answers_like_an_absent_one(self):
        File.objects.filter(pk=self.b.pk).update(deleted_at=timezone.now())
        for role in ("manager", "contributor"):
            with self.subTest(role=role):
                self.invite(role)

                hidden = self.delete(self.b.pk)
                absent = self.delete(uuid.uuid4())

                self.assertEqual(_answer(hidden), _answer(absent))
                self.assertTrue(
                    AlbumItem.objects.filter(album=self.album, file=self.b).exists()
                )

    def test_a_contributor_takes_out_what_they_added_and_nothing_else(self):
        self.invite("contributor")
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 17))
        add_items(self.album, [bobs], added_by=self.bob)

        refused = self.delete(self.a.pk)
        accepted = self.delete(bobs.pk)

        self.assertEqual(refused.status_code, 403)
        self.assertIn("detail", refused.json())
        self.assertEqual(accepted.status_code, 204)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk])

    def test_a_viewer_cannot_remove(self):
        self.invite("viewer")

        self.assertEqual(self.delete(self.a.pk).status_code, 403)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk])

    def test_a_removed_cover_is_forgotten(self):
        Album.objects.filter(pk=self.album.pk).update(cover=self.a)

        self.delete(self.a.pk)

        self.assertIsNone(Album.objects.get(pk=self.album.pk).cover_id)


class AlbumItemBatchTests(AlbumItemsTestCase):
    def test_add_appends_and_answers_the_items_added(self):
        response = self.batch("add", [self.a, self.c, self.b])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["uuid"] for item in response.json()],
            [str(self.c.pk), str(self.b.pk)],
        )
        self.assertEqual(set(response.json()[0]), ITEM_KEYS)
        self.assertEqual(response.json()[0]["added_by"]["username"], "alice")
        self.assertEqual(self._order(self.album), [self.a.pk, self.c.pk, self.b.pk])

    def test_adding_what_is_all_there_answers_an_empty_list(self):
        response = self.batch("add", [self.a])

        self.assertEqual((response.status_code, response.json()), (200, []))

    def test_add_refuses_everything_for_one_photo_out_of_reach(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))

        response = self.batch("add", [self.b, bobs])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"uuids": [f"Item {bobs.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(self._order(self.album), [self.a.pk])

    def test_a_photo_out_of_reach_is_refused_in_the_words_of_an_unknown_one(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))
        nothing = uuid.uuid4()

        hidden = self.post("/batch", {"action": "add", "uuids": [str(bobs.pk)]})
        absent = self.post("/batch", {"action": "add", "uuids": [str(nothing)]})

        self.assertEqual(hidden.status_code, absent.status_code)
        self.assertEqual(
            hidden.json()["uuids"][0].replace(str(bobs.pk), "X"),
            absent.json()["uuids"][0].replace(str(nothing), "X"),
        )

    def test_add_to_someone_elses_album_is_not_found(self):
        bobs = create_album(self.bob, "Bob's")

        response = self.batch("add", [self.a], bobs)

        self.assertEqual(response.status_code, 404)
        self.assertFalse(AlbumItem.objects.filter(album=bobs).exists())

    def test_remove(self):
        self.batch("add", [self.b])

        response = self.batch("remove", [self.a])

        self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self._order(self.album), [self.b.pk])

    def test_remove_refuses_everything_for_one_photo_the_album_does_not_hold(self):
        response = self.batch("remove", [self.a, self.c])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"uuids": [f"Item {self.c.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(self._order(self.album), [self.a.pk])

    def test_malformed_batches(self):
        a = str(self.a.pk)
        for body, field in (
            ({"uuids": [a]}, "action"),
            ({"action": "reorder", "uuids": [a]}, "action"),
            ({"action": ["add"], "uuids": [a]}, "action"),
            ({"action": "add"}, "uuids"),
            ({"action": "add", "uuids": []}, "uuids"),
            ({"action": "add", "uuids": "nope"}, "uuids"),
            ({"action": "add", "uuids": ["not-a-uuid"]}, "uuids"),
            ({"action": "add", "uuids": [a, a]}, "uuids"),
        ):
            response = self.post("/batch", body)

            self.assertEqual(response.status_code, 400, body)
            self.assertIn(field, response.json(), body)

    def test_a_batch_takes_a_thousand_uuids_at_most(self):
        response = self.post(
            "/batch",
            {"action": "add", "uuids": [str(uuid.uuid4()) for _ in range(1001)]},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("uuids", response.json())


class AlbumItemMoveTests(AlbumItemsTestCase):
    sort_mode = Album.SortMode.MANUAL

    def setUp(self):
        super().setUp()
        add_items(self.album, [self.b, self.c], added_by=self.user)

    def move(self, files, **anchors):
        body = {"uuids": [str(f.pk) for f in files]}
        body.update({key: str(anchor.pk) for key, anchor in anchors.items()})
        return self.post("/move", body)

    def test_needs_manual_order(self):
        Album.objects.filter(pk=self.album.pk).update(
            sort_mode=Album.SortMode.CAPTURE_DATE
        )

        response = self.move([self.c])

        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.json())

    def test_before_and_after_an_anchor(self):
        response = self.move([self.c], before=self.a)

        self.assertEqual(_answer(response), (204, b""))
        self.assertEqual(self._order(self.album), [self.c.pk, self.a.pk, self.b.pk])

        response = self.move([self.c], after=self.b)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_without_an_anchor_they_go_to_the_end(self):
        response = self.move([self.a])

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._order(self.album), [self.b.pk, self.c.pk, self.a.pk])

    def test_several_land_in_the_order_named(self):
        response = self.move([self.c, self.a], after=self.b)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._order(self.album), [self.b.pk, self.c.pk, self.a.pk])

    def test_both_anchors_are_refused(self):
        response = self.move([self.a], before=self.b, after=self.b)

        self.assertEqual(response.status_code, 400)
        self.assertIn("after", response.json())

    def test_an_unknown_item_is_refused_under_uuids(self):
        nothing = make_photo(self.user, "out.jpg", _at(2024, 7, 20))

        response = self.move([self.a, nothing], before=self.b)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"uuids": [f"Item {nothing.pk} does not exist or is out of your reach."]},
        )
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_an_unknown_anchor_is_refused_under_its_field(self):
        nothing = make_photo(self.user, "out.jpg", _at(2024, 7, 20))

        for key in ("before", "after"):
            response = self.move([self.a], **{key: nothing})

            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.json(),
                {key: ["This item does not exist or is out of your reach."]},
            )
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_a_photo_cannot_be_moved_next_to_itself(self):
        response = self.move([self.a], after=self.a)

        self.assertEqual(response.status_code, 400)
        self.assertIn("after", response.json())

    def test_malformed_bodies(self):
        a = str(self.a.pk)
        for body, field in (
            ({}, "uuids"),
            ({"uuids": []}, "uuids"),
            ({"uuids": [a, a]}, "uuids"),
            ({"uuids": [a], "before": "nope"}, "before"),
            ({"uuids": [a], "after": "nope"}, "after"),
        ):
            response = self.post("/move", body)

            self.assertEqual(response.status_code, 400, body)
            self.assertIn(field, response.json(), body)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_a_contributor_cannot_reorder(self):
        self.invite("contributor")

        self.assertEqual(self.move([self.a]).status_code, 403)


class InvisibleItemsAnswerLikeAbsentOnesTests(AlbumItemsTestCase):
    """An item a member cannot see gets the answer a uuid that names nothing
    gets, so an album never confirms what it holds out of sight."""

    sort_mode = Album.SortMode.MANUAL

    def setUp(self):
        super().setUp()
        add_items(self.album, [self.b, self.c], added_by=self.user)
        File.objects.filter(pk=self.c.pk).update(deleted_at=timezone.now())

    def assert_same(self, path, body_for):
        """The answer naming the item out of sight reads like the one naming
        nothing, once each uuid is taken out of the message quoting it."""
        nothing = str(uuid.uuid4())
        hidden = self.post(path, body_for(str(self.c.uuid)))
        absent = self.post(path, body_for(nothing))
        self.assertEqual(hidden.status_code, absent.status_code)
        self.assertEqual(
            hidden.content.decode().replace(str(self.c.uuid), "X"),
            absent.content.decode().replace(nothing, "X"),
        )
        return hidden

    def test_a_manager_removing_an_item_out_of_sight(self):
        self.invite("manager")

        hidden = self.assert_same(
            "/batch", lambda f: {"action": "remove", "uuids": [f]}
        )

        self.assertEqual(hidden.status_code, 400)
        self.assertTrue(
            AlbumItem.objects.filter(album=self.album, file=self.c).exists()
        )

    def test_a_contributor_removing_an_item_out_of_sight(self):
        self.invite("contributor")

        self.assert_same("/batch", lambda f: {"action": "remove", "uuids": [f]})

    def test_moving_an_item_out_of_sight(self):
        self.invite("manager")

        hidden = self.assert_same("/move", lambda f: {"uuids": [f]})

        self.assertEqual(hidden.status_code, 400)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_moving_next_to_an_item_out_of_sight(self):
        self.invite("manager")

        for key in ("before", "after"):
            hidden = self.assert_same(
                "/move", lambda f, key=key: {"uuids": [str(self.a.uuid)], key: f}
            )

            self.assertEqual(hidden.status_code, 400)
        self.assertEqual(self._order(self.album), [self.a.pk, self.b.pk, self.c.pk])

    def test_the_owner_too_no_longer_sees_a_trashed_item(self):
        hidden = self.assert_same("/move", lambda f: {"uuids": [f]})

        self.assertEqual(hidden.status_code, 400)
