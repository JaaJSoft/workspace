"""A request about the photos it names does not read everything its caller
can open.

``accessible_file_ids`` lists a user's whole library: right for a list that
crosses their trees (``scope=all``), a cost linear in the library anywhere
else. A page load, a write and the answer of a write name their rows.
"""

from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.files import queries as files_queries
from workspace.files.models import File
from workspace.files.services import tree
from workspace.photos import queries as photos_queries
from workspace.photos.models import Album, MediaItem
from workspace.photos.queries import (
    contributable_among,
    hideable_among,
    library_among,
    visible_item_ids,
)
from workspace.photos.services.albums import create_album
from workspace.photos.services.hidden import hide_files

from .images import make_photo
from .test_hidden import _at

User = get_user_model()
API = "/api/v1/photos"
MAP = override_settings(
    PHOTOS_MAP_TILE_URL="https://tiles.example.test/{z}/{x}/{y}.png",
    PHOTOS_MAP_TILE_URL_DARK="",
    PHOTOS_MAP_TILE_ATTRIBUTION="&copy; Example",
)
# The sidebar counts what each album shows, across every album: a list.
NO_SIDEBAR_ALBUMS = patch(
    "workspace.photos.ui.views._sidebar_albums",
    return_value={"albums": [], "shared_albums": []},
)


class _LibraryReads:
    """Counts the calls to ``accessible_file_ids``, wherever it is read from."""

    def __enter__(self):
        self.patches = [
            patch.object(
                module,
                "accessible_file_ids",
                wraps=files_queries.accessible_file_ids,
            )
            for module in (files_queries, photos_queries)
        ]
        self.mocks = [p.start() for p in self.patches]
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()

    @property
    def count(self):
        return sum(mock.call_count for mock in self.mocks)


class NarrowRequestsTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.team = Group.objects.create(name="Team")
        self.alice.groups.add(self.team)
        self.trips = tree.create_folder(self.alice, "Trips")
        self.beach = make_photo(self.alice, "beach.jpg", _at(2024, 7, 14))
        self.dog = make_photo(
            self.alice, "dog.jpg", _at(2024, 7, 15), parent=self.trips
        )
        team_root = tree.create_folder(self.alice, "Team", group=self.team)
        self.picnic = make_photo(
            self.alice, "picnic.jpg", _at(2024, 5, 5), parent=team_root
        )
        self.album = create_album(
            self.alice, "Summer", files=[self.beach], sort_mode=Album.SortMode.MANUAL
        )
        self.client.force_login(self.alice)

    def tearDown(self):
        cache.clear()

    def assertReadsNoLibrary(self, send, expected_status=200):
        with _LibraryReads() as reads:
            response = send()
        self.assertEqual(response.status_code, expected_status, response.content)
        self.assertEqual(reads.count, 0)
        return response

    def _post(self, url, body):
        return self.client.post(url, body, format="json")

    def test_a_list_across_the_library_does_read_it(self):
        # Without this, a patch gone stale would pass every test below.
        with _LibraryReads() as reads:
            response = self.client.get(f"{API}/media")

        self.assertEqual(response.status_code, 200)
        self.assertGreater(reads.count, 0)

    @MAP
    def test_the_map_of_everything_does_read_it(self):
        with _LibraryReads() as reads:
            response = self.client.get(f"{API}/media/map", {"scope": "all"})

        self.assertEqual(response.status_code, 200)
        self.assertGreater(reads.count, 0)

    @NO_SIDEBAR_ALBUMS
    def test_a_photos_page_with_a_hidden_folder(self, _albums):
        hide_files(self.alice, [self.trips])

        response = self.assertReadsNoLibrary(lambda: self.client.get("/photos"))

        self.assertEqual(
            [folder["uuid"] for folder in response.context["hidden_folders"]],
            [str(self.trips.uuid)],
        )

    def test_the_list_of_what_was_hidden(self):
        hide_files(self.alice, [self.trips, self.beach])

        response = self.assertReadsNoLibrary(lambda: self.client.get(f"{API}/hidden"))

        self.assertEqual(len(response.json()), 2)

    def test_hiding_and_unhiding_a_selection(self):
        uuids = [str(self.beach.uuid), str(self.trips.uuid)]
        self.assertReadsNoLibrary(
            lambda: self._post(
                f"{API}/hidden/batch", {"action": "hide", "uuids": uuids}
            )
        )
        unhidden = self.assertReadsNoLibrary(
            lambda: self._post(
                f"{API}/hidden/batch", {"action": "unhide", "uuids": uuids}
            )
        )
        self.assertEqual(
            [row["uuid"] for row in unhidden.json()], [str(self.beach.uuid)]
        )

    def test_hiding_and_unhiding_one_photo(self):
        url = f"{API}/hidden/{self.beach.uuid}"
        self.assertReadsNoLibrary(lambda: self.client.put(url), 204)
        self.assertReadsNoLibrary(lambda: self.client.delete(url), 204)

    def test_reading_and_correcting_one_photo(self):
        url = f"{API}/media/{self.beach.uuid}"
        self.assertReadsNoLibrary(lambda: self.client.get(url))
        response = self.assertReadsNoLibrary(
            lambda: self.client.patch(
                url, {"latitude": 48.85, "longitude": 2.35}, format="json"
            )
        )
        self.assertEqual(response.json()["latitude"], 48.85)

    def test_correcting_a_selection(self):
        response = self.assertReadsNoLibrary(
            lambda: self._post(
                f"{API}/media/batch",
                {
                    "action": "edit",
                    "uuids": [str(self.dog.uuid), str(self.picnic.uuid)],
                    "data": {"location_mode": "set", "latitude": 1, "longitude": 2},
                },
            )
        )
        self.assertEqual(
            [row["uuid"] for row in response.json()],
            [str(self.dog.uuid), str(self.picnic.uuid)],
        )

    def test_putting_photos_in_an_album_and_taking_them_out(self):
        url = f"{API}/albums/{self.album.uuid}/items/batch"
        uuids = [str(self.dog.uuid), str(self.picnic.uuid)]
        added = self.assertReadsNoLibrary(
            lambda: self._post(url, {"action": "add", "uuids": uuids})
        )
        self.assertEqual([row["uuid"] for row in added.json()], uuids)
        self.assertReadsNoLibrary(
            lambda: self._post(url, {"action": "remove", "uuids": uuids}), 204
        )

    def test_putting_one_photo_in_an_album_and_taking_it_out(self):
        url = f"{API}/albums/{self.album.uuid}/items/{self.dog.uuid}"
        self.assertReadsNoLibrary(lambda: self.client.put(url), 204)
        self.assertReadsNoLibrary(lambda: self.client.delete(url), 204)

    def test_moving_photos_within_an_album(self):
        self._post(
            f"{API}/albums/{self.album.uuid}/items/batch",
            {"action": "add", "uuids": [str(self.dog.uuid)]},
        )
        self.assertReadsNoLibrary(
            lambda: self._post(
                f"{API}/albums/{self.album.uuid}/items/move",
                {"uuids": [str(self.dog.uuid)], "before": str(self.beach.uuid)},
            ),
            204,
        )

    @MAP
    def test_the_map_and_the_list_of_ones_own_photos(self):
        self.client.patch(
            f"{API}/media/{self.beach.uuid}",
            {"latitude": 48.85, "longitude": 2.35},
            format="json",
        )

        points = self.assertReadsNoLibrary(
            lambda: self.client.get(f"{API}/media/map", {"scope": "mine"})
        )
        listed = self.assertReadsNoLibrary(
            lambda: self.client.get(f"{API}/media", {"scope": "mine"})
        )

        self.assertEqual(len(points.json()["points"]), 1)
        self.assertEqual(
            {row["uuid"] for row in listed.json()},
            {str(self.beach.uuid), str(self.dog.uuid)},
        )


@skipUnless(connection.vendor == "sqlite", "counts SQLite VM steps")
class LongSelectionsTests(TestCase):
    """A long selection costs the same whatever else the instance holds.

    Past a few hundred uuids a list goes to SQLite as one JSON array; with
    the trash tested in SQL next to it, SQLite plans the query from the
    ``deleted_at`` index and walks every live file of the instance. The
    parameter limit is lowered so that a few rows take that form. The work
    is counted in VM steps: a timing would be flaky.
    """

    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="pw")
        self.photos = [
            make_photo(self.alice, f"{i}.jpg", _at(2024, 7, 1 + i)) for i in range(20)
        ]
        self.album = create_album(self.alice, "Summer", files=self.photos)
        self.uuids = [photo.uuid for photo in self.photos]

    def _steps(self, ask):
        steps = 0

        def tick():
            nonlocal steps
            steps += 1
            return 0

        connection.ensure_connection()
        connection.connection.set_progress_handler(tick, 100)
        try:
            with sqlite_parameter_limit(640):
                ask()
        finally:
            connection.connection.set_progress_handler(None, 0)
        return steps

    def _elsewhere(self, count):
        bob = User.objects.create_user(username=f"bob{count}", password="pw")
        files = File.objects.bulk_create(
            File(
                owner=bob,
                name=f"{i}.jpg",
                node_type=File.NodeType.FILE,
                path=f"{i}.jpg",
                type="jpeg",
                content=f"{i}.jpg",
            )
            for i in range(count)
        )
        MediaItem.objects.bulk_create(
            MediaItem(
                file=f,
                owner_id=f.owner_id,
                media_type=MediaItem.MediaType.PHOTO,
                analyzed_at=timezone.now(),
            )
            for f in files
        )

    def assertCostsNothingMore(self, ask):
        few = self._steps(ask)
        self._elsewhere(2000)

        self.assertLess(self._steps(ask), few * 2)

    def test_the_photos_one_may_open(self):
        self.assertCostsNothingMore(lambda: list(library_among(self.alice, self.uuids)))

    def test_the_photos_one_may_hide(self):
        self.assertCostsNothingMore(lambda: hideable_among(self.alice, self.uuids))

    def test_the_photos_one_may_add_as_a_member(self):
        self.assertCostsNothingMore(
            lambda: list(contributable_among(self.alice, self.uuids))
        )

    def test_the_items_of_an_album_one_sees(self):
        self.assertCostsNothingMore(
            lambda: visible_item_ids(self.alice, self.album, self.uuids)
        )
