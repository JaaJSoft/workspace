"""What showing a user's albums, groups and shares makes SQLite read: their
own rows, each file looked up by its key, never every live file of the
instance.

The photos sidebar shows all three on every page, so a plan that walks the
files costs every photo of every user, however small the user's own library.
"""

from datetime import UTC, datetime
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase

from workspace.files.models import FileShare, FileTag, Tag
from workspace.files.services import tree
from workspace.files.services.sharing import share_file
from workspace.files.tests.plans import instance_walks
from workspace.photos.models import AlbumShare
from workspace.photos.queries import (
    ALL,
    MINE,
    SHARED,
    _live_media,
    album_files,
    has_shared_photos,
    library_files,
    library_groups,
    library_tags,
    link_files,
)
from workspace.photos.services.album_cards import own_album_cards, shared_album_cards
from workspace.photos.services.album_sharing import share_album
from workspace.photos.services.albums import create_album
from workspace.photos.services.timeline import library_counts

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
        self.team = team
        summer = Tag.objects.create(owner=self.alice, name="Summer")
        for photo in (
            first,
            bobs,
            make_photo(self.bob, "team.jpg", TAKEN, parent=folder),
        ):
            FileTag.objects.create(file=photo, tag=summer)

    def test_listing_every_live_photo_walks_the_instance(self):
        # The control: what the queries below must not do, seen by the same check.
        self.assertTrue(instance_walks(lambda: list(_live_media().values("pk"))))

    def test_the_album_cards(self):
        self.assertEqual(instance_walks(lambda: own_album_cards(self.alice)), [])
        self.assertEqual(instance_walks(lambda: shared_album_cards(self.alice)), [])

    def test_the_photos_of_an_album(self):
        self.assertEqual(
            instance_walks(lambda: list(album_files(self.alice, self.album))), []
        )
        self.assertEqual(instance_walks(lambda: list(link_files(self.album))), [])

    def test_the_groups_holding_photos(self):
        self.assertEqual(instance_walks(lambda: list(library_groups(self.alice))), [])

    def test_the_tags_of_each_scope(self):
        for scope in (MINE, SHARED, ALL, self.team):
            with self.subTest(scope=scope):
                self.assertEqual(
                    instance_walks(lambda s=scope: list(library_tags(self.alice, s))),
                    [],
                )

    def test_the_counts_of_each_scope(self):
        for scope in (MINE, SHARED, ALL, self.team):
            with self.subTest(scope=scope):
                files = library_files(self.alice, scope)
                self.assertEqual(
                    instance_walks(lambda f=files: library_counts(f, UTC)), []
                )

    def test_whether_photos_were_shared(self):
        self.assertEqual(instance_walks(lambda: has_shared_photos(self.alice)), [])
