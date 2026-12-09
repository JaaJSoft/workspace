"""/api/v1/photos/media: the library as a list (each filter alone, the paging,
the one shape a media takes), one media read and corrected, and the batch
that corrects the date and the place of a selection."""

import uuid
from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from PIL import ExifTags
from rest_framework.test import APIClient

from workspace.files.models import File, FileFavorite, FileShare, FileTag, Tag
from workspace.files.services import trash, tree
from workspace.files.services.search_index import index_file
from workspace.files.services.sharing import share_file
from workspace.photos.models import HiddenFile, MediaItem
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album
from workspace.photos.services.analysis import analyze_media
from workspace.photos.tasks import reread_media
from workspace.users.services.settings import set_setting

from .appearances import RED, appearances_on, contact, named_face, seen
from .faces import faces_on, opt_in
from .images import jpeg_bytes, make_photo, make_video, upload

User = get_user_model()

URL = "/api/v1/photos/media"
BATCH = f"{URL}/batch"

MEDIA_KEYS = {
    "uuid",
    "name",
    "type",
    "mime_type",
    "size",
    "taken_at",
    "width",
    "height",
    "duration",
    "latitude",
    "longitude",
    "camera_make",
    "camera_model",
    "sensitive_level",
    "is_blurred",
    "is_favorite",
    "is_hidden",
    "owner",
    "group",
    "tags",
    "thumbnail_url",
    "content_url",
    "download_url",
    "url",
    "created_at",
}


def _at(*args):
    return datetime(*args, tzinfo=UTC)


def _item(file_obj):
    return MediaItem.objects.get(file=file_obj)


def _answer(response):
    return response.status_code, response.content


class MediaApiTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", password="p", first_name="Alice", last_name="Martin"
        )
        self.bob = User.objects.create_user(username="bob", password="p")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.clear()

    def names(self, **query):
        response = self.client.get(URL, query)
        self.assertEqual(response.status_code, 200, response.content)
        return [media["name"] for media in response.json()]

    def assert_refused(self, name, value):
        response = self.client.get(URL, {name: value})
        self.assertEqual(response.status_code, 400, (name, value))
        self.assertEqual(list(response.json()), [name])

    def shared_with_alice(self, name, taken_at, permission=None, **fields):
        photo = make_photo(self.bob, name, taken_at, **fields)
        share_file(
            photo,
            target_user=self.user,
            permission=permission or FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )
        return photo

    def family(self):
        """A group Alice and Bob are in, and the root of its folder."""
        family = Group.objects.create(name="Family")
        family.user_set.add(self.user, self.bob)
        root = tree.create_folder(owner=self.bob, name="Family", group=family)
        return family, root


class MediaListTests(MediaApiTestCase):
    def test_login_required(self):
        self.client.logout()

        self.assertIn(self.client.get(URL).status_code, (401, 403))

    def test_the_most_recently_taken_first_and_undated_last(self):
        make_photo(self.user, "undated.jpg", None)
        make_photo(self.user, "old.jpg", _at(2020, 1, 1))
        make_photo(self.user, "new.jpg", _at(2024, 7, 14))
        make_video(self.user, "clip.webm", _at(2022, 3, 3))

        self.assertEqual(
            self.names(), ["new.jpg", "clip.webm", "old.jpg", "undated.jpg"]
        )

    def test_lists_every_photo_the_caller_can_open_and_nothing_else(self):
        _family, root = self.family()
        make_photo(self.user, "mine.jpg", _at(2024, 7, 1))
        make_photo(self.bob, "group.jpg", _at(2024, 7, 2), parent=root)
        self.shared_with_alice("shared.jpg", _at(2024, 7, 3))
        make_photo(self.bob, "bobs.jpg", _at(2024, 7, 4))
        trashed = make_photo(self.user, "trashed.jpg", _at(2024, 7, 5))
        trash.soft_delete(trashed, acting_user=self.user)
        unanalyzed = upload(self.user, "new.jpg")
        MediaItem.objects.filter(file=unanalyzed).delete()
        upload(self.user, "notes.txt", b"hello")

        self.assertEqual(self.names(), ["shared.jpg", "group.jpg", "mine.jpg"])

    def test_a_media_carries_every_key(self):
        family, root = self.family()
        photo = make_photo(
            self.user,
            "paris.jpg",
            _at(2024, 7, 14, 10, 30),
            width=4000,
            height=3000,
            latitude=48.85,
            longitude=2.29,
            camera_make="Canon",
            camera_model="EOS R6",
            sensitive_level=2,
        )
        File.objects.filter(pk=photo.pk).update(has_thumbnail=True)
        FileFavorite.objects.create(owner=self.user, file=photo)
        tag = Tag.objects.create(
            owner=self.user, name="Trip", color="#ff0000", icon="plane"
        )
        FileTag.objects.create(file=photo, tag=tag)
        make_video(self.bob, "clip.webm", None, parent=root, duration=3.0)

        full, bare = self.client.get(URL).json()

        self.assertEqual(set(full), MEDIA_KEYS)
        self.assertEqual(set(bare), MEDIA_KEYS)
        self.assertEqual(
            {
                key: full[key]
                for key in MEDIA_KEYS
                - {"size", "created_at", "thumbnail_url", "owner", "tags"}
            },
            {
                "uuid": str(photo.pk),
                "name": "paris.jpg",
                "type": "photo",
                "mime_type": "image/jpeg",
                "taken_at": "2024-07-14T10:30:00Z",
                "width": 4000,
                "height": 3000,
                "duration": None,
                "latitude": 48.85,
                "longitude": 2.29,
                "camera_make": "Canon",
                "camera_model": "EOS R6",
                "sensitive_level": 2,
                "is_blurred": False,
                "is_favorite": True,
                "is_hidden": False,
                "group": None,
                "content_url": f"/api/v1/files/{photo.pk}/content",
                "download_url": f"/api/v1/files/{photo.pk}/download",
                "url": f"/photos?scope=all&open={photo.pk}",
            },
        )
        self.assertEqual(
            full["owner"],
            {
                "id": self.user.pk,
                "username": "alice",
                "first_name": "Alice",
                "last_name": "Martin",
                "avatar_url": f"/api/v1/users/{self.user.pk}/avatar",
            },
        )
        self.assertEqual(
            full["tags"],
            [
                {
                    "uuid": str(tag.pk),
                    "name": "Trip",
                    "color": "#ff0000",
                    "icon": "plane",
                }
            ],
        )
        self.assertTrue(
            full["thumbnail_url"].startswith(f"/api/v1/files/{photo.pk}/thumbnail")
        )
        self.assertGreater(full["size"], 0)
        self.assertTrue(full["created_at"].endswith("Z"))
        self.assertEqual(
            {
                key: bare[key]
                for key in (
                    "type",
                    "taken_at",
                    "duration",
                    "latitude",
                    "longitude",
                    "is_favorite",
                    "tags",
                    "thumbnail_url",
                )
            },
            {
                "type": "video",
                "taken_at": None,
                "duration": 3.0,
                "latitude": None,
                "longitude": None,
                "is_favorite": False,
                "tags": [],
                "thumbnail_url": None,
            },
        )
        self.assertEqual(bare["group"], {"id": family.pk, "name": "Family"})
        self.assertEqual(bare["owner"]["username"], "bob")

    def test_a_tag_is_its_owners_alone(self):
        photo = self.shared_with_alice("shared.jpg", _at(2024, 7, 3))
        bobs_tag = Tag.objects.create(owner=self.bob, name="Private")
        FileTag.objects.create(file=photo, tag=bobs_tag)

        (media,) = self.client.get(URL).json()

        self.assertEqual(media["tags"], [])

    def test_a_longer_list_costs_no_more_queries(self):
        tag = Tag.objects.create(owner=self.user, name="Trip")

        def queries():
            self.client.get(URL)
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.client.get(URL).status_code, 200)
            return len(captured)

        FileTag.objects.create(
            file=make_photo(self.user, "a.jpg", _at(2024, 7, 1)), tag=tag
        )
        one = queries()
        for day in (2, 3, 4):
            photo = make_photo(self.user, f"{day}.jpg", _at(2024, 7, day))
            FileTag.objects.create(file=photo, tag=tag)
            FileFavorite.objects.create(owner=self.user, file=photo)

        self.assertEqual(queries(), one)


class MediaPagingTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        for day in (1, 2, 3):
            make_photo(self.user, f"{day}.jpg", _at(2024, 7, day))

    def test_pages_with_limit_and_offset(self):
        first = self.client.get(URL, {"limit": 2})
        last = self.client.get(URL, {"limit": 2, "offset": 2})

        self.assertEqual([m["name"] for m in first.json()], ["3.jpg", "2.jpg"])
        self.assertEqual(first["X-Has-More"], "true")
        self.assertNotIn("X-Total-Count", first)
        self.assertEqual([m["name"] for m in last.json()], ["1.jpg"])
        self.assertEqual(last["X-Has-More"], "false")

    def test_count_adds_the_total(self):
        response = self.client.get(URL, {"limit": 1, "count": "true"})

        self.assertEqual(response["X-Total-Count"], "3")

    def test_past_the_end_is_an_empty_list(self):
        response = self.client.get(URL, {"offset": 10})

        self.assertEqual((response.status_code, response.json()), (200, []))
        self.assertEqual(response["X-Has-More"], "false")

    def test_an_unreadable_page_is_refused(self):
        for name, value in (
            ("limit", "0"),
            ("limit", "1001"),
            ("limit", "many"),
            ("offset", "-1"),
            ("count", "maybe"),
        ):
            self.assert_refused(name, value)

    def test_photos_taken_at_the_same_instant_are_each_listed_once(self):
        for n in range(4):
            make_photo(self.user, f"burst-{n}.jpg", _at(2024, 8, 1))

        listed = []
        for offset in (0, 2, 4, 6):
            listed += self.names(limit=2, offset=offset)

        self.assertEqual(len(listed), 7)
        self.assertEqual(len(set(listed)), 7)


class ScopeFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        self.group, root = self.family()
        make_photo(self.user, "mine.jpg", _at(2024, 7, 1))
        make_photo(self.bob, "group.jpg", _at(2024, 7, 2), parent=root)
        self.shared_with_alice("shared.jpg", _at(2024, 7, 3))

    def test_scope(self):
        self.assertEqual(self.names(scope="mine"), ["mine.jpg"])
        self.assertEqual(self.names(scope="shared"), ["shared.jpg"])
        self.assertEqual(self.names(scope="all"), self.names())
        self.assertEqual(self.names(), ["shared.jpg", "group.jpg", "mine.jpg"])

    def test_an_unknown_scope_is_refused(self):
        self.assert_refused("scope", "theirs")

    def test_group(self):
        other = Group.objects.create(name="Club")
        self.user.groups.add(other)
        club = tree.create_folder(owner=self.user, name="Club", group=other)
        make_photo(self.user, "club.jpg", _at(2024, 7, 4), parent=club)

        self.assertEqual(self.names(group=self.group.pk), ["group.jpg"])
        self.assertEqual(
            self.names(group=f"{self.group.pk},{other.pk}"), ["club.jpg", "group.jpg"]
        )

    def test_a_group_the_caller_is_not_in_lists_like_an_unknown_one(self):
        theirs = Group.objects.create(name="Theirs")
        self.bob.groups.add(theirs)
        root = tree.create_folder(owner=self.bob, name="Theirs", group=theirs)
        make_photo(self.bob, "theirs.jpg", _at(2024, 7, 5), parent=root)

        hidden = self.client.get(URL, {"group": theirs.pk})
        absent = self.client.get(URL, {"group": 999999})

        self.assertEqual((hidden.status_code, hidden.json()), (200, []))
        self.assertEqual(_answer(hidden), _answer(absent))
        self.assertEqual(self.names(group_name="Theirs"), [])

    def test_a_malformed_group_is_refused(self):
        self.assert_refused("group", "family")

    def test_group_name_matches_whole_ignoring_case_and_accents(self):
        Group.objects.filter(pk=self.group.pk).update(name="Été")

        self.assertEqual(self.names(group_name="ete"), ["group.jpg"])
        self.assertEqual(self.names(group_name="ÉTÉ"), ["group.jpg"])
        self.assertEqual(self.names(group_name="Ét"), [])
        self.assertEqual(self.names(group_name="nobody"), [])


class TypeFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        make_photo(self.user, "photo.jpg", _at(2024, 7, 1))
        make_video(self.user, "clip.webm", _at(2024, 7, 2))

    def test_type(self):
        self.assertEqual(self.names(type="photo"), ["photo.jpg"])
        self.assertEqual(self.names(type="video"), ["clip.webm"])
        self.assertEqual(self.names(type="photo,video"), ["clip.webm", "photo.jpg"])

    def test_an_unknown_type_is_refused(self):
        self.assert_refused("type", "audio")
        self.assert_refused("type", "all")


class TagFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        self.trip = Tag.objects.create(owner=self.user, name="Voyage d'été")
        self.work = Tag.objects.create(owner=self.user, name="Work")
        both = make_photo(self.user, "both.jpg", _at(2024, 7, 3))
        FileTag.objects.create(file=both, tag=self.trip)
        FileTag.objects.create(file=both, tag=self.work)
        FileTag.objects.create(
            file=make_photo(self.user, "trip.jpg", _at(2024, 7, 2)), tag=self.trip
        )
        make_photo(self.user, "plain.jpg", _at(2024, 7, 1))

    def test_tag(self):
        self.assertEqual(self.names(tag=str(self.trip.pk)), ["both.jpg", "trip.jpg"])
        self.assertEqual(self.names(tag=str(self.work.pk)), ["both.jpg"])

    def test_several_tags_list_a_photo_carrying_two_of_them_once(self):
        both = f"{self.trip.pk},{self.work.pk}"

        self.assertEqual(self.names(tag=both), ["both.jpg", "trip.jpg"])

    def test_tag_name_matches_whole_ignoring_case_and_accents(self):
        self.assertEqual(self.names(tag_name="voyage d'ete"), ["both.jpg", "trip.jpg"])
        self.assertEqual(self.names(tag_name="voyage"), [])
        self.assertEqual(
            self.names(tag_name="work,voyage d'été"), ["both.jpg", "trip.jpg"]
        )

    def test_someone_elses_tag_lists_like_an_unknown_one(self):
        shared = self.shared_with_alice("shared.jpg", _at(2024, 7, 4))
        theirs = Tag.objects.create(owner=self.bob, name="Secret")
        FileTag.objects.create(file=shared, tag=theirs)

        hidden = self.client.get(URL, {"tag": str(theirs.pk)})
        absent = self.client.get(URL, {"tag": str(uuid.uuid4())})

        self.assertEqual((hidden.status_code, hidden.json()), (200, []))
        self.assertEqual(_answer(hidden), _answer(absent))
        self.assertEqual(self.names(tag_name="Secret"), [])

    def test_a_malformed_tag_is_refused(self):
        self.assert_refused("tag", "trip")


@faces_on
@appearances_on
class PeopleFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        opt_in(self.user)
        self.lea = contact(self.user, "Léa")
        self.portrait = make_photo(self.user, "portrait.jpg", _at(2024, 7, 3))
        self.face = named_face(self.user, self.portrait, self.lea)
        self.stranger = make_photo(self.user, "stranger.jpg", _at(2024, 7, 2))
        self.unnamed = named_face(self.user, self.stranger, None).cluster
        make_photo(self.user, "landscape.jpg", _at(2024, 7, 1))

    def test_cluster(self):
        self.assertEqual(
            self.names(cluster=str(self.face.cluster_id)), ["portrait.jpg"]
        )
        self.assertEqual(self.names(cluster=str(self.unnamed.pk)), ["stranger.jpg"])
        self.assertEqual(
            self.names(cluster=f"{self.unnamed.pk},{self.face.cluster_id}"),
            ["portrait.jpg", "stranger.jpg"],
        )

    def test_person_lists_the_photos_of_every_cluster_named_after_them(self):
        other_look = make_photo(self.user, "older.jpg", _at(2010, 1, 1))
        named_face(self.user, other_look, None, cluster=self.unnamed)
        type(self.unnamed).objects.filter(pk=self.unnamed.pk).update(person=self.lea)

        self.assertEqual(
            self.names(person=str(self.lea.pk)),
            ["portrait.jpg", "stranger.jpg", "older.jpg"],
        )

    def test_person_lists_the_photos_where_they_were_named_by_their_body(self):
        back = make_photo(self.user, "back.jpg", _at(2024, 7, 4))
        seen(self.user, back, RED, person=self.lea)

        self.assertEqual(
            self.names(person=str(self.lea.pk)), ["back.jpg", "portrait.jpg"]
        )

    def test_someone_elses_cluster_or_contact_lists_like_an_unknown_one(self):
        opt_in(self.bob)
        theirs = make_photo(self.bob, "theirs.jpg", _at(2024, 7, 5))
        share_file(
            theirs,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )
        their_contact = contact(self.bob, "Mallory")
        their_face = named_face(self.bob, theirs, their_contact)

        for name, value in (
            ("cluster", their_face.cluster_id),
            ("person", their_contact.pk),
        ):
            hidden = self.client.get(URL, {name: str(value)})
            absent = self.client.get(URL, {name: str(uuid.uuid4())})

            self.assertEqual((hidden.status_code, hidden.json()), (200, []), name)
            self.assertEqual(_answer(hidden), _answer(absent))

    def test_a_malformed_cluster_or_person_is_refused(self):
        self.assert_refused("cluster", "nope")
        self.assert_refused("person", "lea")


class AlbumFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        self.a = make_photo(self.user, "a.jpg", _at(2024, 7, 1))
        self.b = make_photo(self.user, "b.jpg", _at(2024, 7, 2))
        make_photo(self.user, "c.jpg", _at(2024, 7, 3))
        self.album = create_album(self.user, "Été 2024", files=[self.a, self.b])
        self.other = create_album(self.user, "Other", files=[self.b])

    def test_album(self):
        self.assertEqual(self.names(album=str(self.album.pk)), ["b.jpg", "a.jpg"])
        self.assertEqual(self.names(album=str(self.other.pk)), ["b.jpg"])
        self.assertEqual(
            self.names(album=f"{self.album.pk},{self.other.pk}"), ["b.jpg", "a.jpg"]
        )

    def test_album_name_matches_the_whole_title_ignoring_case_and_accents(self):
        self.assertEqual(self.names(album_name="ete 2024"), ["b.jpg", "a.jpg"])
        self.assertEqual(self.names(album_name="ete"), [])

    def test_an_album_out_of_reach_lists_like_an_unknown_one(self):
        shared = self.shared_with_alice("shared.jpg", _at(2024, 7, 4))
        theirs = create_album(self.bob, "Secret", files=[shared])

        hidden = self.client.get(URL, {"album": str(theirs.pk)})
        absent = self.client.get(URL, {"album": str(uuid.uuid4())})

        self.assertEqual((hidden.status_code, hidden.json()), (200, []))
        self.assertEqual(_answer(hidden), _answer(absent))
        self.assertEqual(self.names(album_name="Secret"), [])

    def test_an_album_shared_with_the_caller_lists_what_they_can_open_of_it(self):
        shared = self.shared_with_alice("shared.jpg", _at(2024, 7, 4))
        private = make_photo(self.bob, "private.jpg", _at(2024, 7, 5))
        theirs = create_album(self.bob, "Trip", files=[shared, private])
        share_album(theirs, role="viewer", acting_user=self.bob, user=self.user)

        self.assertEqual(self.names(album=str(theirs.pk)), ["shared.jpg"])

    def test_a_malformed_album_is_refused(self):
        self.assert_refused("album", "summer")


class FlagFilterTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        self.starred = make_photo(
            self.user, "starred.jpg", _at(2024, 7, 3), latitude=48.85, longitude=2.29
        )
        FileFavorite.objects.create(owner=self.user, file=self.starred)
        self.secret = make_photo(self.user, "secret.jpg", _at(2024, 7, 2))
        HiddenFile.objects.create(owner=self.user, file=self.secret)
        make_photo(self.user, "plain.jpg", _at(2024, 7, 1))

    def test_favorite(self):
        self.assertEqual(self.names(favorite="true"), ["starred.jpg"])
        self.assertEqual(self.names(favorite="false"), ["plain.jpg"])

    def test_someone_elses_star_is_not_the_callers(self):
        shared = self.shared_with_alice("shared.jpg", _at(2024, 7, 4))
        FileFavorite.objects.create(owner=self.bob, file=shared)

        self.assertEqual(self.names(favorite="true"), ["starred.jpg"])

    def test_what_the_caller_hid_is_left_out_unless_asked_for(self):
        self.assertEqual(self.names(), ["starred.jpg", "plain.jpg"])
        self.assertEqual(self.names(hidden="false"), ["starred.jpg", "plain.jpg"])

    def test_hidden_lists_the_hidden_ones_alone(self):
        self.assertEqual(self.names(hidden="true"), ["secret.jpg"])
        (media,) = self.client.get(URL, {"hidden": "true"}).json()
        self.assertTrue(media["is_hidden"])

    def test_include_hidden_lists_them_along_with_the_rest(self):
        response = self.client.get(URL, {"include_hidden": "true"})

        self.assertEqual(
            [(m["name"], m["is_hidden"]) for m in response.json()],
            [("starred.jpg", False), ("secret.jpg", True), ("plain.jpg", False)],
        )
        self.assertEqual(
            self.names(include_hidden="false"), ["starred.jpg", "plain.jpg"]
        )

    def test_a_photo_under_a_hidden_folder_is_hidden_too(self):
        folder = tree.create_folder(owner=self.user, name="Private")
        make_photo(self.user, "inside.jpg", _at(2024, 7, 5), parent=folder)
        HiddenFile.objects.create(owner=self.user, file=folder)

        self.assertEqual(self.names(hidden="true"), ["inside.jpg", "secret.jpg"])
        self.assertNotIn("inside.jpg", self.names())

    def test_a_hidden_group_folder_leaves_a_personal_one_of_the_same_path_alone(self):
        """The personal photo has no group to compare with the hidden folder's:
        unknown to SQL, the flag came out null, and a null flag was neither
        hidden nor visible, so the photo was in no list at all."""
        _family, root = self.family()
        make_photo(self.bob, "theirs.jpg", _at(2024, 7, 6), parent=root)
        own = tree.create_folder(owner=self.user, name="Family")
        make_photo(self.user, "mine.jpg", _at(2024, 7, 5), parent=own)
        HiddenFile.objects.create(owner=self.user, file=root)

        self.assertIn("mine.jpg", self.names())
        self.assertNotIn("theirs.jpg", self.names())
        self.assertEqual(
            self.names(hidden="true", scope="mine"), ["secret.jpg"], "mine.jpg is not"
        )
        everything = self.names(include_hidden="true")
        self.assertIn("mine.jpg", everything)
        self.assertIn("theirs.jpg", everything)

    def test_what_someone_else_hid_stays_in_the_callers_list(self):
        shared = self.shared_with_alice("shared.jpg", _at(2024, 7, 4))
        HiddenFile.objects.create(owner=self.bob, file=shared)

        self.assertIn("shared.jpg", self.names())

    def test_has_location(self):
        self.assertEqual(self.names(has_location="true"), ["starred.jpg"])
        self.assertEqual(self.names(has_location="false"), ["plain.jpg"])

    def test_an_unreadable_boolean_is_refused(self):
        for name in ("favorite", "hidden", "include_hidden", "has_location"):
            self.assert_refused(name, "maybe")

    def test_filters_narrow_together(self):
        self.assertEqual(self.names(favorite="true", has_location="false"), [])
        self.assertEqual(
            self.names(favorite="true", has_location="true", type="photo"),
            ["starred.jpg"],
        )


class TakenRangeFilterTests(MediaApiTestCase):
    """A day is the caller's own: each instant here falls on another day in
    UTC than in the zone pinned."""

    def test_east_of_utc_the_evening_is_already_the_next_day(self):
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        # 01:00 on the 15th in Tokyo, the 14th in UTC.
        make_photo(self.user, "night.jpg", _at(2024, 7, 14, 16))
        make_photo(self.user, "noon.jpg", _at(2024, 7, 14, 3))

        self.assertEqual(self.names(taken_after="2024-07-15"), ["night.jpg"])
        self.assertEqual(self.names(taken_before="2024-07-14"), ["noon.jpg"])
        self.assertEqual(
            self.names(taken_after="2024-07-14", taken_before="2024-07-14"),
            ["noon.jpg"],
        )

    def test_west_of_utc_the_early_hours_are_still_the_day_before(self):
        set_setting(self.user, "core", "timezone", "America/Los_Angeles")
        # 20:00 on the 14th in Los Angeles, the 15th in UTC.
        make_photo(self.user, "evening.jpg", _at(2024, 7, 15, 3))
        make_photo(self.user, "next.jpg", _at(2024, 7, 15, 12))

        self.assertEqual(self.names(taken_before="2024-07-14"), ["evening.jpg"])
        self.assertEqual(self.names(taken_after="2024-07-15"), ["next.jpg"])

    def test_the_day_is_the_callers_whatever_zone_the_request_runs_in(self):
        # A token or force_authenticate request runs in UTC: the filter
        # still cuts the day in the caller's zone.
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        make_photo(self.user, "night.jpg", _at(2024, 7, 14, 16))
        client = APIClient()
        client.force_authenticate(self.user)

        response = client.get(URL, {"taken_after": "2024-07-15"})

        self.assertEqual([m["name"] for m in response.json()], ["night.jpg"])

    def test_both_bounds_are_inclusive(self):
        make_photo(self.user, "first.jpg", _at(2024, 7, 14, 0, 0))
        make_photo(self.user, "last.jpg", _at(2024, 7, 14, 23, 59, 59))
        make_photo(self.user, "after.jpg", _at(2024, 7, 15, 0, 0))

        self.assertEqual(
            self.names(taken_after="2024-07-14", taken_before="2024-07-14"),
            ["last.jpg", "first.jpg"],
        )

    def test_an_undated_photo_is_in_no_range(self):
        make_photo(self.user, "undated.jpg", None)

        self.assertEqual(self.names(taken_after="1900-01-01"), [])
        self.assertEqual(self.names(taken_before="2100-01-01"), [])

    def test_an_unreadable_day_is_refused_under_its_parameter(self):
        for name in ("taken_after", "taken_before"):
            self.assert_refused(name, "yesterday")
            self.assert_refused(name, "2024-02-30")


class OrderingTests(MediaApiTestCase):
    def setUp(self):
        super().setUp()
        make_photo(self.user, "b.jpg", _at(2024, 7, 1))
        make_photo(self.user, "a.jpg", _at(2024, 7, 3))
        make_photo(self.user, "c.jpg", None)

    def test_taken_at(self):
        self.assertEqual(self.names(ordering="taken_at"), ["b.jpg", "a.jpg", "c.jpg"])
        self.assertEqual(self.names(ordering="-taken_at"), ["a.jpg", "b.jpg", "c.jpg"])

    def test_name(self):
        self.assertEqual(self.names(ordering="name"), ["a.jpg", "b.jpg", "c.jpg"])
        self.assertEqual(self.names(ordering="-name"), ["c.jpg", "b.jpg", "a.jpg"])

    def test_an_unknown_field_is_refused(self):
        self.assert_refused("ordering", "size")
        self.assert_refused("ordering", "taken_at,name")


class SearchFilterTests(MediaApiTestCase):
    def photo(self, name, taken_at, **fields):
        photo = make_photo(self.user, name, taken_at, **fields)
        # The index is written by a task on commit, which a TestCase never reaches.
        index_file(photo)
        return photo

    def test_q_matches_the_name(self):
        self.photo("sunset beach.jpg", _at(2024, 7, 1))
        self.photo("mountain.jpg", _at(2024, 7, 2))

        self.assertEqual(self.names(q="sunset"), ["sunset beach.jpg"])
        self.assertEqual(self.names(q="nothing"), [])

    def test_q_narrows_along_with_the_other_filters(self):
        self.photo("sunset photo.jpg", _at(2024, 7, 1))
        clip = make_video(self.user, "sunset clip.webm", _at(2024, 7, 2))
        index_file(clip)

        self.assertEqual(self.names(q="sunset", type="video"), ["sunset clip.webm"])

    def test_an_empty_q_is_no_filter(self):
        self.photo("a.jpg", _at(2024, 7, 1))

        self.assertEqual(self.names(q=" "), ["a.jpg"])

    def test_q_never_reaches_someone_elses_photos(self):
        index_file(make_photo(self.bob, "sunset.jpg", _at(2024, 7, 1)))

        self.assertEqual(self.names(q="sunset"), [])


class MediaDetailTests(MediaApiTestCase):
    def url(self, media_uuid):
        return f"{URL}/{media_uuid}"

    def test_reads_one_media_as_the_list_does(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))

        response = self.client.get(self.url(photo.pk))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), MEDIA_KEYS)
        self.assertEqual(response.json(), self.client.get(URL).json()[0])

    def test_a_hidden_photo_is_still_read_and_says_so(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        HiddenFile.objects.create(owner=self.user, file=photo)

        response = self.client.get(self.url(photo.pk))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_hidden"])

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))
        trashed = make_photo(self.user, "trashed.jpg", _at(2024, 7, 14))
        trash.soft_delete(trashed, acting_user=self.user)
        notes = upload(self.user, "notes.txt", b"hello")
        absent = self.client.get(self.url(uuid.uuid4()))

        for file_obj in (bobs, trashed, notes):
            hidden = self.client.get(self.url(file_obj.pk))

            self.assertEqual(hidden.status_code, 404, file_obj.name)
            self.assertEqual(_answer(hidden), _answer(absent))
        self.assertIn("detail", absent.json())

    def test_put_and_delete_are_not_offered(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))

        self.assertEqual(
            self.client.put(
                self.url(photo.pk), {}, content_type="application/json"
            ).status_code,
            405,
        )
        self.assertEqual(self.client.delete(self.url(photo.pk)).status_code, 405)


class MediaPatchTests(MediaApiTestCase):
    def patch(self, media_uuid, body):
        return self.client.patch(
            f"{URL}/{media_uuid}", body, content_type="application/json"
        )

    def file_dated_photo(self):
        """A JPEG its EXIF dates 2024-07-14 12:00 UTC and places in Paris."""
        photo = upload(
            self.user,
            "trip.jpg",
            jpeg_bytes(
                taken="2024:07:14 14:00:00",
                offset="+02:00",
                gps={
                    ExifTags.GPS.GPSLatitudeRef: "N",
                    ExifTags.GPS.GPSLatitude: (48.0, 51.0, 30.0),
                    ExifTags.GPS.GPSLongitudeRef: "E",
                    ExifTags.GPS.GPSLongitude: (2.0, 17.0, 40.0),
                },
            ),
        )
        analyze_media(photo)
        return photo

    def test_the_date_and_the_place_are_written_together_or_not_at_all(self):
        scan = make_photo(self.user, "scan.jpg", _at(2024, 7, 14))
        self.client.raise_request_exception = False

        with patch(
            "workspace.photos.views.media.capture_details.set_location",
            side_effect=RuntimeError("the place could not be written"),
        ):
            response = self.patch(
                scan.pk,
                {
                    "taken_at": "1998-07-12T12:30:00Z",
                    "latitude": 48.85,
                    "longitude": 2.35,
                },
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(MediaItem.objects.get(file=scan).taken_at, _at(2024, 7, 14))

    def test_sets_the_date(self):
        scan = make_photo(self.user, "scan.jpg", None)

        response = self.patch(scan.pk, {"taken_at": "1998-07-12T12:30:00Z"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), MEDIA_KEYS)
        self.assertEqual(response.json()["taken_at"], "1998-07-12T12:30:00Z")
        item = _item(scan)
        self.assertEqual(item.taken_at, _at(1998, 7, 12, 12, 30))
        self.assertTrue(item.taken_at_by_user)
        self.assertFalse(item.location_by_user)

    def test_an_instant_is_kept_as_it_is_whatever_the_callers_zone(self):
        scan = make_photo(self.user, "scan.jpg", None)
        for zone in ("Asia/Tokyo", "America/Los_Angeles"):
            set_setting(self.user, "core", "timezone", zone)

            response = self.patch(scan.pk, {"taken_at": "1998-07-12T23:30:00+02:00"})

            self.assertEqual(response.json()["taken_at"], "1998-07-12T21:30:00Z", zone)
            self.assertEqual(_item(scan).taken_at, _at(1998, 7, 12, 21, 30))

    def test_an_instant_of_the_hour_the_clocks_go_back_over_is_kept(self):
        # 02:30 happens twice in Paris that night: 00:30 UTC, then 01:30 UTC.
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        scan = make_photo(self.user, "scan.jpg", None)

        for instant in ("2024-10-27T00:30:00Z", "2024-10-27T01:30:00Z"):
            response = self.patch(scan.pk, {"taken_at": instant})

            self.assertEqual(response.json()["taken_at"], instant)

    def test_null_hands_the_date_back_to_the_file(self):
        photo = self.file_dated_photo()
        self.patch(photo.pk, {"taken_at": "1998-07-12T12:30:00Z"})

        with (
            patch.object(reread_media, "delay", side_effect=reread_media),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.patch(photo.pk, {"taken_at": None})

        self.assertEqual(response.status_code, 200)
        item = _item(photo)
        self.assertFalse(item.taken_at_by_user)
        self.assertEqual(item.taken_at, _at(2024, 7, 14, 12))

    def test_null_on_a_date_never_corrected_reads_nothing_again(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))

        with patch.object(reread_media, "delay") as delay:
            response = self.patch(photo.pk, {"taken_at": None})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["taken_at"], "2024-07-14T00:00:00Z")
        delay.assert_not_called()

    def test_sets_the_place(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14), altitude=35.0)

        response = self.patch(photo.pk, {"latitude": 43.2965, "longitude": 5.3698})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (response.json()["latitude"], response.json()["longitude"]),
            (43.2965, 5.3698),
        )
        item = _item(photo)
        self.assertEqual((item.latitude, item.longitude), (43.2965, 5.3698))
        self.assertIsNone(item.altitude)
        self.assertTrue(item.location_by_user)
        self.assertEqual(item.taken_at, _at(2024, 7, 14))
        self.assertFalse(item.taken_at_by_user)

    def test_null_for_both_removes_the_place(self):
        photo = make_photo(
            self.user, "a.jpg", _at(2024, 7, 14), latitude=1.0, longitude=2.0
        )

        response = self.patch(photo.pk, {"latitude": None, "longitude": None})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (response.json()["latitude"], response.json()["longitude"]), (None, None)
        )
        item = _item(photo)
        self.assertIsNone(item.latitude)
        self.assertTrue(item.location_by_user)

    def test_the_date_and_the_place_at_once(self):
        photo = make_photo(self.user, "a.jpg", None)

        response = self.patch(
            photo.pk,
            {"taken_at": "1998-07-12T12:30:00Z", "latitude": 10, "longitude": 20},
        )

        self.assertEqual(response.status_code, 200)
        item = _item(photo)
        self.assertEqual(
            (item.taken_at, item.latitude, item.longitude),
            (_at(1998, 7, 12, 12, 30), 10.0, 20.0),
        )

    def test_one_coordinate_without_the_other_is_refused(self):
        photo = make_photo(
            self.user, "a.jpg", _at(2024, 7, 14), latitude=1.0, longitude=2.0
        )

        for body, field in (
            ({"latitude": 10}, "longitude"),
            ({"longitude": 10}, "latitude"),
            ({"latitude": 10, "longitude": None}, "longitude"),
            ({"latitude": None, "longitude": 10}, "longitude"),
        ):
            response = self.patch(photo.pk, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), [field], body)
        item = _item(photo)
        self.assertEqual((item.latitude, item.longitude), (1.0, 2.0))
        self.assertFalse(item.location_by_user)

    def test_unreadable_values_are_refused_under_their_field(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))

        for body, field in (
            ({"taken_at": "yesterday"}, "taken_at"),
            ({"latitude": 91, "longitude": 0}, "latitude"),
            ({"latitude": 0, "longitude": 181}, "longitude"),
            ({"latitude": "north", "longitude": 0}, "latitude"),
        ):
            response = self.patch(photo.pk, body)

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), [field], body)
        self.assertFalse(_item(photo).taken_at_by_user)

    def test_what_the_library_read_cannot_be_written(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14), width=64)

        response = self.patch(
            photo.pk,
            {"name": "b.jpg", "width": 1, "type": "video", "is_favorite": True},
        )

        self.assertEqual(response.status_code, 200)
        photo.refresh_from_db()
        self.assertEqual(photo.name, "a.jpg")
        self.assertEqual((_item(photo).width, _item(photo).media_type), (64, "photo"))
        self.assertFalse(response.json()["is_favorite"])

    def test_a_photo_shared_with_the_caller_cannot_be_corrected(self):
        # Read & write lets the recipient replace the content, not what the
        # owner sees of it.
        for permission in (
            FileShare.Permission.READ_ONLY,
            FileShare.Permission.READ_WRITE,
        ):
            bobs = self.shared_with_alice(
                f"{permission}.jpg", _at(2024, 7, 14), permission
            )

            response = self.patch(bobs.pk, {"taken_at": "1998-07-12T12:30:00Z"})

            self.assertEqual(response.status_code, 403, permission)
            self.assertIn("detail", response.json())
            self.assertEqual(_item(bobs).taken_at, _at(2024, 7, 14))
            self.assertFalse(_item(bobs).taken_at_by_user)

    def test_a_group_photo_another_member_added_can_be_corrected(self):
        _family, root = self.family()
        picnic = make_photo(self.bob, "picnic.jpg", _at(2024, 7, 14), parent=root)

        response = self.patch(picnic.pk, {"taken_at": "2024-07-14T01:00:00Z"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_item(picnic).taken_at, _at(2024, 7, 14, 1))

    def test_a_file_out_of_reach_answers_like_an_unknown_one(self):
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))
        trashed = make_photo(self.user, "trashed.jpg", _at(2024, 7, 14))
        trash.soft_delete(trashed, acting_user=self.user)
        body = {"taken_at": "1998-07-12T12:30:00Z"}
        absent = self.patch(uuid.uuid4(), body)

        for file_obj in (bobs, trashed):
            hidden = self.patch(file_obj.pk, body)

            self.assertEqual(hidden.status_code, 404, file_obj.name)
            self.assertEqual(_answer(hidden), _answer(absent))
            self.assertFalse(_item(file_obj).taken_at_by_user)


class MediaBatchTests(MediaApiTestCase):
    def edit(self, files, **data):
        return self.client.post(
            BATCH,
            {"action": "edit", "uuids": [str(f.pk) for f in files], "data": data},
            content_type="application/json",
        )

    def test_shifts_the_selection(self):
        a = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 10))
        scan = make_photo(self.user, "scan.jpg", None)

        response = self.edit([a, scan], date_mode="shift", shift_minutes=-120)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(m["uuid"], m["taken_at"]) for m in response.json()],
            [(str(a.pk), "2024-07-14T08:00:00Z"), (str(scan.pk), None)],
        )
        self.assertEqual(set(response.json()[0]), MEDIA_KEYS)
        self.assertEqual(_item(a).taken_at, _at(2024, 7, 14, 8))
        self.assertIsNone(_item(scan).taken_at)

    def test_sets_a_date_in_the_callers_timezone(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        scan = make_photo(self.user, "scan.jpg", None)

        response = self.edit([scan], date_mode="set", date="1998-07-12", time="14:30")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_item(scan).taken_at, _at(1998, 7, 12, 12, 30))

    def test_a_date_set_from_a_token_is_still_in_the_callers_timezone(self):
        # Such a request runs in UTC: 00:30 in Tokyo is still the 11th there.
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        scan = make_photo(self.user, "scan.jpg", None)
        client = APIClient()
        client.force_authenticate(self.user)

        response = client.post(
            BATCH,
            {
                "action": "edit",
                "uuids": [str(scan.pk)],
                "data": {"date_mode": "set", "date": "1998-07-12", "time": "00:30"},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_item(scan).taken_at, _at(1998, 7, 11, 15, 30))

    def test_without_a_time_each_keeps_its_own_and_an_undated_one_lands_at_noon(self):
        a = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 8, 15))
        scan = make_photo(self.user, "scan.jpg", None)

        self.edit([a, scan], date_mode="set", date="1998-07-12")

        self.assertEqual(_item(a).taken_at, _at(1998, 7, 12, 8, 15))
        self.assertEqual(_item(scan).taken_at, _at(1998, 7, 12, 12))

    def test_sets_the_date_and_the_place_at_once(self):
        a = make_photo(self.user, "a.jpg", None)

        response = self.edit(
            [a],
            date_mode="set",
            date="1998-07-12",
            location_mode="set",
            latitude=43.2965,
            longitude=5.3698,
        )

        self.assertEqual(response.status_code, 200)
        (media,) = response.json()
        self.assertEqual((media["latitude"], media["longitude"]), (43.2965, 5.3698))
        self.assertEqual(media["taken_at"], "1998-07-12T12:00:00Z")
        self.assertEqual(_item(a).latitude, 43.2965)

    def test_removes_the_place(self):
        a = make_photo(self.user, "a.jpg", None, latitude=1.0, longitude=2.0)

        response = self.edit([a], location_mode="clear")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()[0]["latitude"])
        self.assertIsNone(_item(a).latitude)
        self.assertTrue(_item(a).location_by_user)

    def test_restore_hands_the_date_and_the_place_back_to_the_file(self):
        photo = upload(
            self.user,
            "trip.jpg",
            jpeg_bytes(
                taken="2024:07:14 14:00:00",
                offset="+02:00",
                gps={
                    ExifTags.GPS.GPSLatitudeRef: "N",
                    ExifTags.GPS.GPSLatitude: (48.0, 51.0, 30.0),
                    ExifTags.GPS.GPSLongitudeRef: "E",
                    ExifTags.GPS.GPSLongitude: (2.0, 17.0, 40.0),
                },
            ),
        )
        analyze_media(photo)
        self.edit(
            [photo],
            date_mode="shift",
            shift_minutes=180,
            location_mode="set",
            latitude=1,
            longitude=2,
        )
        self.assertEqual(_item(photo).taken_at, _at(2024, 7, 14, 15))

        with (
            patch.object(reread_media, "delay", side_effect=reread_media),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.edit([photo], date_mode="restore", location_mode="restore")

        self.assertEqual(response.status_code, 200)
        item = _item(photo)
        self.assertEqual(item.taken_at, _at(2024, 7, 14, 12))
        self.assertAlmostEqual(item.latitude, 48.8583, places=3)
        self.assertFalse(item.taken_at_by_user)
        self.assertFalse(item.location_by_user)

    def test_the_rows_come_back_in_the_order_asked(self):
        a = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        b = make_photo(self.user, "b.jpg", _at(2024, 7, 15))

        response = self.edit([a, b], location_mode="clear")

        self.assertEqual([m["name"] for m in response.json()], ["a.jpg", "b.jpg"])

    def test_refuses_an_empty_correction(self):
        a = make_photo(self.user, "a.jpg", None)

        for body in (
            {"action": "edit", "uuids": [str(a.pk)]},
            {"action": "edit", "uuids": [str(a.pk)], "data": {}},
        ):
            response = self.client.post(BATCH, body, content_type="application/json")

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), ["data"])

    def test_refuses_incomplete_or_out_of_range_values(self):
        a = make_photo(self.user, "a.jpg", None)

        for data, field in (
            ({"date_mode": "shift"}, "shift_minutes"),
            ({"date_mode": "shift", "shift_minutes": 0}, "shift_minutes"),
            ({"date_mode": "set"}, "date"),
            ({"date_mode": "set", "date": "12/07/1998"}, "date"),
            ({"location_mode": "set", "latitude": 10}, "longitude"),
            ({"location_mode": "set", "latitude": 91, "longitude": 0}, "latitude"),
            ({"location_mode": "set", "latitude": 0, "longitude": 181}, "longitude"),
            ({"date_mode": "move"}, "date_mode"),
            ({"location_mode": "move"}, "location_mode"),
        ):
            with self.subTest(data=data):
                response = self.edit([a], **data)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json().keys(), {"data"})
                self.assertEqual(list(response.json()["data"]), [field])
        self.assertFalse(_item(a).taken_at_by_user)
        self.assertFalse(_item(a).location_by_user)

    def test_refuses_malformed_batches(self):
        a = str(make_photo(self.user, "a.jpg", None).pk)
        data = {"location_mode": "clear"}

        for body, field in (
            ({"uuids": [a], "data": data}, "action"),
            ({"action": "delete", "uuids": [a], "data": data}, "action"),
            ({"action": "edit", "data": data}, "uuids"),
            ({"action": "edit", "uuids": [], "data": data}, "uuids"),
            ({"action": "edit", "uuids": ["nope"], "data": data}, "uuids"),
            ({"action": "edit", "uuids": [a, a], "data": data}, "uuids"),
        ):
            response = self.client.post(BATCH, body, content_type="application/json")

            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(list(response.json()), [field], body)

    def test_one_file_out_of_reach_refuses_everything_like_an_unknown_one(self):
        mine = make_photo(self.user, "mine.jpg", _at(2024, 7, 14))
        bobs = make_photo(self.bob, "bob.jpg", _at(2024, 7, 14))
        trashed = make_photo(self.user, "trashed.jpg", _at(2024, 7, 14))
        trash.soft_delete(trashed, acting_user=self.user)
        unanalyzed = upload(self.user, "new.jpg")
        MediaItem.objects.filter(file=unanalyzed).delete()
        nothing = uuid.uuid4()
        absent = self.client.post(
            BATCH,
            {
                "action": "edit",
                "uuids": [str(mine.pk), str(nothing)],
                "data": {"date_mode": "shift", "shift_minutes": 60},
            },
            content_type="application/json",
        )

        for file_obj in (bobs, trashed, unanalyzed):
            hidden = self.edit([mine, file_obj], date_mode="shift", shift_minutes=60)

            self.assertEqual(hidden.status_code, 400, file_obj.name)
            self.assertEqual(
                hidden.json(),
                {
                    "uuids": [
                        f"Item {file_obj.pk} does not exist or is out of your reach."
                    ]
                },
            )
            self.assertEqual(
                hidden.content.decode().replace(str(file_obj.pk), "X"),
                absent.content.decode().replace(str(nothing), "X"),
            )
        self.assertEqual(_item(mine).taken_at, _at(2024, 7, 14))
        self.assertFalse(_item(mine).taken_at_by_user)
        self.assertFalse(_item(trashed).taken_at_by_user)

    def test_one_file_without_edit_rights_refuses_everything(self):
        mine = make_photo(self.user, "mine.jpg", _at(2024, 7, 14))
        bobs = self.shared_with_alice("bob.jpg", _at(2024, 7, 14))

        response = self.edit(
            [mine, bobs],
            date_mode="shift",
            shift_minutes=60,
            location_mode="set",
            latitude=1,
            longitude=2,
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(), {"detail": "One or more photos cannot be corrected."}
        )
        # Nothing changed: not even the caller's own photo.
        for file_obj in (mine, bobs):
            item = _item(file_obj)
            self.assertEqual(item.taken_at, _at(2024, 7, 14))
            self.assertIsNone(item.latitude)
            self.assertFalse(item.taken_at_by_user)

    def test_a_photo_shared_read_write_cannot_be_corrected_either(self):
        # Read & write lets the recipient replace the content, not what the
        # owner sees of it.
        bobs = self.shared_with_alice(
            "bob.jpg", _at(2024, 7, 14), FileShare.Permission.READ_WRITE
        )

        response = self.edit([bobs], location_mode="clear")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(_item(bobs).location_by_user)

    def test_a_group_photo_another_member_added_can_be_corrected(self):
        _family, root = self.family()
        picnic = make_photo(self.bob, "picnic.jpg", _at(2024, 7, 14), parent=root)

        response = self.edit([picnic], date_mode="shift", shift_minutes=60)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_item(picnic).taken_at, _at(2024, 7, 14, 1))

    def test_a_hidden_photo_can_still_be_corrected(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        HiddenFile.objects.create(owner=self.user, file=photo)

        response = self.edit([photo], date_mode="shift", shift_minutes=60)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()[0]["is_hidden"])
        self.assertEqual(_item(photo).taken_at, _at(2024, 7, 14, 1))
