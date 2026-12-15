from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase

from workspace.core.module_registry import SearchScope, registry
from workspace.core.services.search import search_modules
from workspace.files.models import FileShare
from workspace.files.services import tree
from workspace.files.services.search_index import index_file
from workspace.files.services.sharing import share_file
from workspace.photos.models import Album
from workspace.photos.search import search_albums, search_photos
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album
from workspace.users.services.settings import set_setting

from .images import make_photo as _make_photo
from .images import make_video as _make_video
from .images import upload


def make_photo(*args, **kwargs):
    # The index is written by a task on commit, which a TestCase never reaches.
    file_obj = _make_photo(*args, **kwargs)
    index_file(file_obj)
    return file_obj


User = get_user_model()


class SearchPhotosTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def tearDown(self):
        cache.clear()

    def test_hit_opens_the_timeline_on_the_capture_day(self):
        f = make_photo(
            self.user, "sunset-beach.jpg", datetime(2024, 7, 14, 20, tzinfo=UTC)
        )

        [hit] = search_photos("sunset", self.user, 10)

        self.assertEqual(hit.url, f"/photos?date=2024-07-14&open={f.uuid}")
        self.assertEqual(hit.module_slug, "photos")
        self.assertEqual(hit.date, "14 Jul 2024")

    def test_a_video_is_found_like_a_photo(self):
        f = _make_video(
            self.user, "sunset-drone.webm", datetime(2024, 7, 14, 20, tzinfo=UTC)
        )
        index_file(f)
        make_photo(self.user, "sunset-beach.jpg", datetime(2024, 7, 13, 20, tzinfo=UTC))

        hits = {hit.name: hit for hit in search_photos("sunset", self.user, 10)}

        self.assertEqual(hits["sunset-drone.webm"].type_icon, "video")
        self.assertEqual(
            hits["sunset-drone.webm"].url, f"/photos?date=2024-07-14&open={f.uuid}"
        )
        self.assertEqual(hits["sunset-beach.jpg"].type_icon, "image")

    def test_capture_day_is_the_users_local_day(self):
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        f = make_photo(self.user, "late.jpg", datetime(2024, 7, 14, 22, 30, tzinfo=UTC))

        [hit] = search_photos("late", self.user, 10)

        self.assertEqual(hit.url, f"/photos?date=2024-07-15&open={f.uuid}")

    def test_a_photo_past_the_last_day_opens_on_it(self):
        # Already the year 10000 in Tokyo.
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        f = make_photo(
            self.user, "clock.jpg", datetime(9999, 12, 31, 23, 30, tzinfo=UTC)
        )

        [hit] = search_photos("clock", self.user, 10)

        self.assertEqual(hit.url, f"/photos?date=9999-12-31&open={f.uuid}")

    def test_undated_hit_opens_the_undated_bucket(self):
        f = make_photo(self.user, "receipt-scan.png", None)

        [hit] = search_photos("receipt", self.user, 10)

        self.assertEqual(hit.url, f"/photos?date=undated&open={f.uuid}")
        self.assertIsNone(hit.date)

    def test_only_photos_the_user_can_open(self):
        bob = User.objects.create_user(username="bob", password="p")
        make_photo(bob, "sunset-bob.jpg", datetime(2024, 7, 14, tzinfo=UTC))
        index_file(upload(self.user, "sunset-notes.txt", b"sunset"))
        index_file(upload(self.user, "sunset-fresh.jpg"))

        self.assertEqual(search_photos("sunset", self.user, 10), [])

    def test_a_group_photo_opens_in_the_all_library(self):
        bob = User.objects.create_user(username="bob", password="p")
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        root = tree.create_folder(owner=bob, name="Family", group=family)
        f = make_photo(
            bob, "sunset-family.jpg", datetime(2024, 7, 14, tzinfo=UTC), parent=root
        )

        [hit] = search_photos("sunset", self.user, 10)

        self.assertEqual(hit.url, f"/photos?scope=all&date=2024-07-14&open={f.uuid}")
        self.assertEqual([t.label for t in hit.tags], ["Family"])

    def test_a_shared_photo_is_found_without_its_owners_folder(self):
        bob = User.objects.create_user(username="bob", password="p")
        folder = tree.create_folder(owner=bob, name="Bob private")
        f = make_photo(
            bob, "sunset-shared.jpg", datetime(2024, 7, 14, tzinfo=UTC), parent=folder
        )
        share_file(
            f,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=bob,
        )

        [hit] = search_photos("sunset", self.user, 10)

        self.assertEqual(hit.url, f"/photos?scope=all&date=2024-07-14&open={f.uuid}")
        self.assertEqual(hit.tags, ())


class UnifiedSearchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.photo = make_photo(
            self.user, "sunset-beach.jpg", datetime(2024, 7, 14, 20, tzinfo=UTC)
        )

    @patch("workspace.core.services.search.is_module_slug_visible", return_value=True)
    def test_the_photos_row_supersedes_the_files_row(self, _visible):
        hits = [
            h
            for h in search_modules("sunset", self.user)
            if h["uuid"] == str(self.photo.uuid)
        ]

        self.assertEqual([h["provider_slug"] for h in hits], ["photos"])

    @patch("workspace.core.services.search.is_module_slug_visible")
    def test_a_user_without_the_module_still_gets_the_files_row(self, visible):
        visible.side_effect = lambda user, slug: slug != "photos"

        hits = [
            h
            for h in search_modules("sunset", self.user)
            if h["uuid"] == str(self.photo.uuid)
        ]

        self.assertEqual([h["provider_slug"] for h in hits], ["files"])


class RegistrationTests(TestCase):
    def test_module_is_out_of_preview(self):
        module = registry.get("photos")

        self.assertFalse(module.preview)
        self.assertEqual(module.url, "/photos")

    def test_search_provider_refines_files(self):
        self.assertIn("files", registry.refinements().get("photos", ()))

    def test_palette_commands(self):
        urls = {
            c.url for c in registry.get_active_commands() if c.module_slug == "photos"
        }

        self.assertEqual(
            urls,
            {
                "/photos",
                "/photos?favorites=1",
                "/photos?type=video",
                "/photos?date=undated",
            },
        )


class SearchAlbumsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def tearDown(self):
        cache.clear()

    def test_albums_by_title_come_first_and_open_the_album(self):
        album = create_album(self.user, "Sunset walks")
        make_photo(self.user, "sunset-beach.jpg", datetime(2024, 7, 14, tzinfo=UTC))
        create_album(User.objects.create_user(username="bob", password="p"), "Sunset")

        hits = search_photos("sunset", self.user, 10)

        self.assertEqual([h.name for h in hits], ["Sunset walks", "sunset-beach.jpg"])
        self.assertEqual(hits[0].url, f"/photos/albums/{album.uuid}")
        self.assertEqual(hits[0].type_icon, "book-image")

    def test_albums_count_against_the_limit(self):
        create_album(self.user, "Sunset walks")
        make_photo(self.user, "sunset-beach.jpg", datetime(2024, 7, 14, tzinfo=UTC))

        self.assertEqual(
            [h.name for h in search_photos("sunset", self.user, 1)], ["Sunset walks"]
        )

    def test_a_title_is_found_whatever_its_accents_and_case(self):
        create_album(self.user, "Été 2025")
        create_album(self.user, "Noel")

        self.assertEqual(
            [h.name for h in search_albums("ete 2025", self.user, 10)], ["Été 2025"]
        )
        self.assertEqual(
            [h.name for h in search_albums("NOËL", self.user, 10)], ["Noel"]
        )


class SearchPhotosScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        bob = User.objects.create_user(username="bob", password="p")
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        day = datetime(2024, 7, 14, tzinfo=UTC)

        make_photo(self.user, "sunset-mine.jpg", day)
        root = tree.create_folder(owner=bob, name="Family", group=family)
        make_photo(bob, "sunset-family.jpg", day, parent=root)
        shared = make_photo(bob, "sunset-shared.jpg", day)
        share_file(
            shared,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=bob,
        )
        create_album(self.user, "Sunset walks")
        Album.objects.create(owner=bob, group=family, title="Sunset family")
        share_album(
            create_album(bob, "Sunset trip"),
            role="viewer",
            acting_user=bob,
            user=self.user,
        )

    def tearDown(self):
        cache.clear()

    def _names(self, scope):
        return {h.name for h in search_photos("sunset", self.user, 10, scope=scope)}

    def test_all_reaches_group_and_shared_photos_and_albums(self):
        self.assertEqual(
            self._names(SearchScope.ALL),
            {
                "sunset-mine.jpg",
                "sunset-family.jpg",
                "sunset-shared.jpg",
                "Sunset walks",
                "Sunset family",
                "Sunset trip",
            },
        )

    def test_mine_keeps_personal_photos_and_albums(self):
        self.assertEqual(
            self._names(SearchScope.MINE), {"sunset-mine.jpg", "Sunset walks"}
        )
