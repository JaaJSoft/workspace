from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.files.models import FileScan, FileShare, FileTag, Tag
from workspace.files.sensitivity import MAX_LEVEL
from workspace.files.services import trash, tree
from workspace.files.services.sharing import share_file
from workspace.photos.queries import (
    ALL,
    MINE,
    SHARED,
    has_shared_photos,
    library_files,
    library_groups,
    library_tags,
    media_type_counts,
    unanalyzed_count,
)

from .images import make_photo, make_video, upload

User = get_user_model()


def _at(*args):
    return datetime(*args, tzinfo=UTC)


class LibraryFilesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def test_analyzed_live_personal_images(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        upload(self.user, "unanalyzed.jpg")
        trashed = make_photo(self.user, "trashed.jpg", _at(2024, 7, 14))
        trash.soft_delete(trashed, acting_user=self.user)

        self.assertEqual(list(library_files(self.user)), [photo])

    def test_a_row_left_on_a_file_that_is_no_longer_an_image_is_ignored(self):
        f = make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        type(f).objects.filter(pk=f.pk).update(type="text")

        self.assertEqual(list(library_files(self.user)), [])


class LibraryTagsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def test_tags_on_photos_with_their_photo_count(self):
        summer = Tag.objects.create(owner=self.user, name="Summer")
        work = Tag.objects.create(owner=self.user, name="Work")
        for name in ("a.jpg", "b.jpg"):
            FileTag.objects.create(
                file=make_photo(self.user, name, _at(2024, 7, 14)), tag=summer
            )
        # A tagged document counts neither for Summer nor as a reason to list Work.
        FileTag.objects.create(file=upload(self.user, "notes.txt", b"x"), tag=summer)
        FileTag.objects.create(file=upload(self.user, "plan.txt", b"x"), tag=work)

        self.assertEqual(
            [(t.name, t.photo_count) for t in library_tags(self.user)],
            [("Summer", 2)],
        )

    def _tagged(self, owner, name, tag, **fields):
        photo = make_photo(owner, name, _at(2024, 7, 14), **fields)
        FileTag.objects.create(file=photo, tag=tag)
        return photo

    def test_tags_come_by_name_whatever_their_case(self):
        for name in ("zoo", "Autumn", "beach"):
            self._tagged(
                self.user,
                f"{name}.jpg",
                Tag.objects.create(owner=self.user, name=name),
            )

        self.assertEqual(
            [t.name for t in library_tags(self.user)], ["Autumn", "beach", "zoo"]
        )

    def test_another_users_tag_is_not_listed(self):
        bob = User.objects.create_user(username="bob", password="p")
        self._tagged(self.user, "a.jpg", Tag.objects.create(owner=bob, name="Bob's"))

        self.assertEqual(list(library_tags(self.user)), [])

    def test_a_trashed_photo_is_not_counted(self):
        summer = Tag.objects.create(owner=self.user, name="Summer")
        self._tagged(self.user, "a.jpg", summer)
        trash.soft_delete(
            self._tagged(self.user, "b.jpg", summer), acting_user=self.user
        )

        self.assertEqual(
            [(t.name, t.photo_count) for t in library_tags(self.user)],
            [("Summer", 1)],
        )

    def test_each_scope_counts_its_own_photos(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        carol = User.objects.create_user(username="carol", password="p")
        summer = Tag.objects.create(owner=self.user, name="Summer")
        self._tagged(self.user, "mine.jpg", summer)
        folder = tree.create_folder(owner=self.user, name="Team", group=team)
        for name in ("one.jpg", "two.jpg"):
            photo = make_photo(self.user, name, _at(2024, 7, 14), parent=folder)
            FileTag.objects.create(file=photo, tag=summer)
        shared = self._tagged(carol, "shared.jpg", summer)
        share_file(
            shared,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=carol,
        )

        def counts(scope):
            return [(t.name, t.photo_count) for t in library_tags(self.user, scope)]

        self.assertEqual(counts(MINE), [("Summer", 1)])
        self.assertEqual(counts(team), [("Summer", 2)])
        self.assertEqual(counts(SHARED), [("Summer", 1)])
        self.assertEqual(counts(ALL), [("Summer", 4)])

    def test_what_the_blur_preference_blurs_is_counted_apart(self):
        summer = Tag.objects.create(owner=self.user, name="Summer")
        self._tagged(self.user, "a.jpg", summer)
        self._tagged(self.user, "b.jpg", summer, sensitive_level=MAX_LEVEL)

        def counts(blurred):
            return [
                (t.name, t.photo_count)
                for t in library_tags(self.user, blurred=blurred)
            ]

        self.assertEqual(counts(None), [("Summer", 2)])
        self.assertEqual(counts(False), [("Summer", 1)])
        self.assertEqual(counts(True), [("Summer", 1)])


class MediaTypeCountsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def test_photos_and_videos_are_counted_apart(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        make_photo(self.user, "undated.jpg", None)
        make_video(self.user, "clip.webm", _at(2024, 7, 20))

        self.assertEqual(
            media_type_counts(library_files(self.user)), {"photos": 2, "videos": 1}
        )

    def test_only_the_files_it_is_handed_count(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14))
        clip = make_video(self.user, "clip.webm", _at(2024, 7, 20))

        self.assertEqual(
            media_type_counts(library_files(self.user).exclude(pk=clip.pk)),
            {"photos": 1, "videos": 0},
        )

    def test_an_empty_library_counts_none_of_either(self):
        upload(self.user, "unanalyzed.jpg")

        self.assertEqual(
            media_type_counts(library_files(self.user)), {"photos": 0, "videos": 0}
        )


class UnanalyzedCountTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def test_counts_the_users_images_without_a_row(self):
        upload(self.user, "a.jpg")
        upload(self.user, "b.jpg")
        make_photo(self.user, "done.jpg", _at(2024, 7, 14))
        upload(self.user, "notes.txt", b"x")
        upload(User.objects.create_user(username="bob", password="p"), "c.jpg")

        self.assertEqual(unanalyzed_count(self.user), 2)

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantined_image_is_not_waiting_for_anything(self):
        f = upload(self.user, "bad.jpg")
        FileScan.objects.create(
            file=f,
            status=FileScan.Status.INFECTED,
            content_hash=f.content_hash,
            scanned_at=timezone.now(),
        )

        self.assertEqual(unanalyzed_count(self.user), 0)


class ScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        bob = User.objects.create_user(username="bob", password="p")
        self.family = Group.objects.create(name="Family")
        self.team = Group.objects.create(name="Team")
        self.strangers = Group.objects.create(name="Strangers")
        self.user.groups.add(self.family, self.team)
        self.mine = make_photo(self.user, "mine.jpg", _at(2024, 7, 14))
        self.family_photo = self._group_photo(bob, self.family, "family.jpg")
        self.strangers_photo = self._group_photo(bob, self.strangers, "other.jpg")
        self.carol = User.objects.create_user(username="carol", password="p")
        self.shared_photo = make_photo(self.carol, "shared.jpg", _at(2024, 7, 12))
        share_file(
            self.shared_photo,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.carol,
        )

    def _group_photo(self, owner, group, name):
        root = tree.create_folder(owner=owner, name=group.name, group=group)
        return make_photo(owner, name, _at(2024, 7, 14), parent=root)

    def test_mine_is_the_default(self):
        self.assertEqual(list(library_files(self.user)), [self.mine])
        self.assertEqual(list(library_files(self.user, MINE)), [self.mine])

    def test_all_is_every_photo_the_user_can_open(self):
        self.assertEqual(
            set(library_files(self.user, ALL)),
            {self.mine, self.family_photo, self.shared_photo},
        )

    def test_shared_is_what_other_people_shared_with_the_user(self):
        self.assertEqual(list(library_files(self.user, SHARED)), [self.shared_photo])
        self.assertTrue(has_shared_photos(self.user))
        self.assertFalse(has_shared_photos(self.carol))

    def test_a_share_through_a_group_counts_too(self):
        dave = User.objects.create_user(username="dave", password="p")
        via_group = make_photo(dave, "team.jpg", _at(2024, 7, 11))
        share_file(
            via_group,
            target_group=self.team,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=dave,
        )

        self.assertIn(via_group, library_files(self.user, SHARED))
        self.assertIn(via_group, library_files(self.user, ALL))

    def test_a_photo_the_user_shared_is_not_shared_with_them(self):
        share_file(
            self.mine,
            target_group=self.family,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.user,
        )

        self.assertNotIn(self.mine, library_files(self.user, SHARED))

    def test_a_trashed_shared_photo_drops_out(self):
        trash.soft_delete(self.shared_photo, acting_user=self.carol)

        self.assertEqual(list(library_files(self.user, SHARED)), [])
        self.assertNotIn(self.shared_photo, library_files(self.user, ALL))

    def test_a_group_reads_that_group_alone(self):
        self.assertEqual(
            list(library_files(self.user, self.family)), [self.family_photo]
        )
        self.assertEqual(list(library_files(self.user, self.team)), [])

    def test_a_group_the_user_is_not_in_reads_as_empty(self):
        self.assertEqual(list(library_files(self.user, self.strangers)), [])

    def test_library_groups_are_the_users_groups_holding_photos(self):
        self.assertEqual(list(library_groups(self.user)), [self.family])

    def test_unanalyzed_count_follows_the_scope(self):
        root = self.family_photo.parent
        upload(User.objects.get(username="bob"), "fresh.jpg", parent=root)

        self.assertEqual(unanalyzed_count(self.user), 0)
        self.assertEqual(unanalyzed_count(self.user, ALL), 1)
        self.assertEqual(unanalyzed_count(self.user, self.family), 1)
        self.assertEqual(unanalyzed_count(self.user, SHARED), 0)
