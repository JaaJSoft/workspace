"""What showing a user's albums, groups and shares makes SQLite read: their
own rows, each file looked up by its key, never every live file of the
instance.

The photos sidebar shows all three on every page, so a plan that walks the
files costs every photo of every user, however small the user's own library.
Without statistics (a database ``PRAGMA optimize`` has not analyzed yet),
SQLite rates ``deleted_at IS NULL`` the narrowest condition of such a query
and plans it from that index.
"""

import re
from datetime import UTC, datetime
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from workspace.files.models import File, FileShare
from workspace.files.services import tree
from workspace.files.services.sharing import share_file
from workspace.photos.models import AlbumShare
from workspace.photos.queries import (
    _live_media,
    album_files,
    has_shared_photos,
    library_groups,
    link_files,
)
from workspace.photos.services.album_cards import own_album_cards, shared_album_cards
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album

from .images import make_photo

User = get_user_model()
TAKEN = datetime(2024, 7, 14, tzinfo=UTC)


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class InstanceWalkTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="p")
        self.bob = User.objects.create_user(username="bob", password="p")
        team = Group.objects.create(name="Team")
        self.alice.groups.add(team)
        self.bob.groups.add(team)
        first = make_photo(self.alice, "first.jpg", TAKEN)
        second = make_photo(self.alice, "second.jpg", TAKEN)
        self.album = create_album(self.alice, "Summer", files=[first, second])
        # A chosen cover and a fallback one: both cover queries run.
        create_album(self.alice, "Winter", files=[second])
        self.album.cover = first
        self.album.save(update_fields=["cover"])

        bobs = make_photo(self.bob, "bobs.jpg", TAKEN)
        share_file(
            bobs,
            target_user=self.alice,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.bob,
        )
        share_album(
            create_album(self.bob, "Trip", files=[bobs]),
            role=AlbumShare.Role.VIEWER,
            acting_user=self.bob,
            user=self.alice,
        )
        folder = tree.create_folder(self.bob, "Team", group=team)
        make_photo(self.bob, "team.jpg", TAKEN, parent=folder)

    def _walks(self, run):
        """The plan lines of the queries *run* makes that read every live
        file: through the index of ``deleted_at`` alone, or a scan."""
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(
                cursor, File._meta.db_table
            )
        trash_indexes = [
            name
            for name, constraint in constraints.items()
            if constraint["index"] and constraint["columns"] == ["deleted_at"]
        ]
        self.assertTrue(trash_indexes, constraints)
        with CaptureQueriesContext(connection) as captured:
            run()
        walks = []
        for query in captured.captured_queries:
            sql = query["sql"]
            if not sql.startswith("SELECT"):
                continue
            # Django reuses an alias (U0, V0) for a table of each subquery.
            tables = {}
            for table, alias in re.findall(r'"(\w+)" "(\w+)"', sql):
                tables.setdefault(alias, set()).add(table)
            files = {File._meta.db_table} | {
                alias
                for alias, names in tables.items()
                if names == {File._meta.db_table}
            }
            with connection.cursor() as cursor:
                cursor.execute("EXPLAIN QUERY PLAN " + sql)
                plan = [row[-1] for row in cursor.fetchall()]
            for line in plan:
                scanned = re.match(r"SCAN (\w+)", line)
                if (scanned and scanned.group(1) in files) or any(
                    f"INDEX {index} " in line for index in trash_indexes
                ):
                    walks.append(line)
        return walks

    def test_listing_every_live_photo_walks_the_instance(self):
        # The control: what the queries below must not do, seen by the same check.
        self.assertTrue(self._walks(lambda: list(_live_media().values("pk"))))

    def test_the_album_cards(self):
        self.assertEqual(self._walks(lambda: own_album_cards(self.alice)), [])
        self.assertEqual(self._walks(lambda: shared_album_cards(self.alice)), [])

    def test_the_photos_of_an_album(self):
        self.assertEqual(
            self._walks(lambda: list(album_files(self.alice, self.album))), []
        )
        self.assertEqual(self._walks(lambda: list(link_files(self.album))), [])

    def test_the_groups_holding_photos(self):
        self.assertEqual(self._walks(lambda: list(library_groups(self.alice))), [])

    def test_whether_photos_were_shared(self):
        self.assertEqual(self._walks(lambda: has_shared_photos(self.alice)), [])
