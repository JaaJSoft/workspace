"""The library's figures kept between page loads (services/library_figures.py):
read back until what they count changes, counted again once it has."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings

from workspace.files.models import File, FileScan, FileShare, Tag
from workspace.files.sensitivity import MAX_LEVEL
from workspace.files.services import trash, tree
from workspace.files.services.hard_delete import delete_for_good
from workspace.files.services.marks import set_favorite
from workspace.files.services.scanning.base import ScanVerdict
from workspace.files.services.scanning.scan import scan_and_record
from workspace.files.services.sharing import share_file
from workspace.files.services.tags import tag_files, untag_files
from workspace.files.services.tree_versions import trees_of_changed
from workspace.files.tests.plans import instance_walks
from workspace.photos.models import MediaItem
from workspace.photos.queries import ALL, MINE, SHARED
from workspace.photos.services import auto_tags, library_figures
from workspace.photos.services.analysis import (
    analyze_media,
    forget_media,
    redate_from_name,
)
from workspace.photos.services.capture_details import set_taken_at, shift_taken_at
from workspace.photos.services.hidden import hide_files, unhide_files
from workspace.photos.services.library_figures import (
    capture_years,
    sidebar_tags,
    type_counts,
)
from workspace.photos.services.photo_embeddings import embed_file
from workspace.photos.services.sensitive_photos import check_photo, mark_sensitive
from workspace.users.services.settings import set_setting

from .embeddings import RED, embeddings_on, library_photo
from .images import jpeg_bytes, make_photo, make_video, upload
from .test_auto_tags import _COLOUR_VOCABULARY
from .test_sensitive_photos import detection_on

User = get_user_model()

TOKYO = ZoneInfo("Asia/Tokyo")
LOS_ANGELES = ZoneInfo("America/Los_Angeles")


def _at(*args):
    return datetime(*args, tzinfo=UTC)


def _counts(photos=0, videos=0):
    return {"photos": photos, "videos": videos}


def _names(tags):
    return [(tag.name, tag.photo_count) for tag in tags]


class _Infected:
    def scan(self, stream, *, name=""):
        stream.read()
        return ScanVerdict(status=FileScan.Status.INFECTED, signature="Unit.Test")


class FiguresTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")


class KeptFiguresTests(FiguresTestCase):
    def test_a_second_read_counts_nothing_again(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        tag = Tag.objects.create(owner=self.user, name="Summer")
        tag_files(tag, [make_photo(self.user, "b.jpg", _at(2023, 1, 1, 12)).pk])
        type_counts(self.user, MINE)
        capture_years(self.user, MINE, UTC)
        sidebar_tags(self.user, MINE)

        with self.assertNumQueries(0):
            self.assertEqual(type_counts(self.user, MINE), _counts(photos=2))
            self.assertEqual(
                capture_years(self.user, MINE, UTC), [(2024, 1), (2023, 1)]
            )
        # The tags themselves are read again.
        with self.assertNumQueries(1):
            self.assertEqual(_names(sidebar_tags(self.user, MINE)), [("Summer", 1)])

    def test_each_view_of_the_library_is_kept_apart(self):
        favorite = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_video(self.user, "clip.webm", _at(2023, 7, 14, 12))
        set_favorite(self.user, [favorite.pk], True)

        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1, videos=1))
        self.assertEqual(
            type_counts(self.user, MINE, favorites=True), _counts(photos=1)
        )
        self.assertEqual(
            capture_years(self.user, MINE, UTC, media_type=MediaItem.MediaType.VIDEO),
            [(2023, 1)],
        )
        self.assertEqual(capture_years(self.user, MINE, UTC), [(2024, 1), (2023, 1)])

    def test_no_new_query_reads_the_files_of_the_whole_instance(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        tag = Tag.objects.create(owner=self.user, name="Summer")
        tag_files(tag, [photo.pk])

        self.assertEqual(
            instance_walks(
                lambda: (
                    sidebar_tags(self.user, MINE),
                    trees_of_changed([photo.pk]),
                )
            ),
            [],
        )


class TreeWritesTests(FiguresTestCase):
    """What files writes in the tree moves the figures counted from it."""

    def test_an_analysis_brings_a_photo_in(self):
        photo = upload(self.user, "a.jpg", jpeg_bytes(taken="2024:07:14 12:00:00"))
        self.assertEqual(type_counts(self.user, MINE), _counts())

        analyze_media(photo)

        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))
        self.assertEqual(capture_years(self.user, MINE, UTC), [(2024, 1)])

    def test_trashing_and_restoring_take_a_photo_out_and_back(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        trash.soft_delete(photo, acting_user=self.user)
        self.assertEqual(type_counts(self.user, MINE), _counts())

        trash.restore(photo, acting_user=self.user)
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

    def test_a_deletion_for_good_takes_a_photo_out(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        delete_for_good(photo, acting_user=self.user)

        self.assertEqual(type_counts(self.user, MINE), _counts())

    def test_a_photo_moved_to_a_group_leaves_one_library_for_the_other(self):
        team = Group.objects.create(name="Team")
        self.user.groups.add(team)
        root = tree.create_folder(owner=self.user, name="Team", group=team)
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))
        self.assertEqual(type_counts(self.user, team), _counts())

        tree.move(photo, root, acting_user=self.user)

        self.assertEqual(type_counts(self.user, MINE), _counts())
        self.assertEqual(type_counts(self.user, team), _counts(photos=1))

    def test_a_photo_another_member_adds_to_the_group_counts(self):
        team = Group.objects.create(name="Team")
        bob = User.objects.create_user(username="bob", password="p")
        self.user.groups.add(team)
        bob.groups.add(team)
        root = tree.create_folder(owner=bob, name="Team", group=team)
        self.assertEqual(type_counts(self.user, team), _counts())

        make_photo(bob, "a.jpg", _at(2024, 7, 14, 12), parent=root)

        self.assertEqual(type_counts(self.user, team), _counts(photos=1))

    @override_settings(FILES_MALWARE_SCAN_ENABLED=True)
    def test_a_quarantined_photo_leaves(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        scan_and_record(photo, _Infected())

        self.assertEqual(type_counts(self.user, MINE), _counts())

    def test_a_file_no_longer_a_photo_leaves(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        forget_media(photo)

        self.assertEqual(type_counts(self.user, MINE), _counts())


class CaptureDateTests(FiguresTestCase):
    def test_a_date_set_by_hand_moves_the_photo_to_its_year(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(capture_years(self.user, MINE, UTC), [(2024, 1)])

        set_taken_at([photo.pk], datetime(2019, 5, 1).date(), None, UTC)

        self.assertEqual(capture_years(self.user, MINE, UTC), [(2019, 1)])

    def test_a_shift_moves_the_photo_to_its_year(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(capture_years(self.user, MINE, UTC), [(2024, 1)])

        shift_taken_at([photo.pk], -timedelta(days=366))

        self.assertEqual(capture_years(self.user, MINE, UTC), [(2023, 1)])

    def test_a_name_that_dates_a_photo_moves_it_out_of_undated(self):
        photo = make_photo(self.user, "scan.jpg", None)
        tree.rename(photo, "2019-05-01 Wedding.jpg", acting_user=self.user)
        # Read between the rename and its re-dating, which follows it late.
        self.assertEqual(capture_years(self.user, MINE, UTC), [(None, 1)])

        redate_from_name(photo)

        self.assertEqual(capture_years(self.user, MINE, UTC), [(2019, 1)])

    def test_years_are_counted_in_the_zone_asked_for(self):
        # 20:00 UTC on New Year's Eve: already 2024 in Tokyo, still 2023 in
        # Los Angeles.
        make_photo(self.user, "a.jpg", _at(2023, 12, 31, 20))

        self.assertEqual(capture_years(self.user, MINE, TOKYO), [(2024, 1)])
        self.assertEqual(capture_years(self.user, MINE, LOS_ANGELES), [(2023, 1)])


class UsersOwnMarksTests(FiguresTestCase):
    def test_a_tag_put_on_and_taken_off_shows_in_the_sidebar(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        summer = Tag.objects.create(owner=self.user, name="Summer")
        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [])

        tag_files(summer, [photo.pk])
        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [("Summer", 1)])

        untag_files(summer, [photo.pk])
        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [])

    def test_a_renamed_tag_shows_under_its_new_name(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        summer = Tag.objects.create(owner=self.user, name="Summer")
        tag_files(summer, [photo.pk])
        sidebar_tags(self.user, MINE)

        Tag.objects.filter(pk=summer.pk).update(name="Holidays")

        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [("Holidays", 1)])

    @embeddings_on
    @patch.object(auto_tags, "CLASSIC_TAGS", _COLOUR_VOCABULARY)
    def test_an_automatic_tag_shows_in_the_sidebar(self):
        photo = library_photo(self.user, "red.jpg", RED, embed=False)
        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [])

        embed_file(photo)

        self.assertEqual(_names(sidebar_tags(self.user, MINE)), [("Red", 1)])

    def test_a_favorite_counts_in_the_favorites(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE, favorites=True), _counts())

        set_favorite(self.user, [photo.pk], True)

        self.assertEqual(
            type_counts(self.user, MINE, favorites=True), _counts(photos=1)
        )

    def test_hiding_and_showing_a_photo(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        hide_files(self.user, [photo])
        self.assertEqual(type_counts(self.user, MINE), _counts())

        unhide_files(self.user, [photo.pk])
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))


class SensitiveTests(FiguresTestCase):
    """Under the Hide preference, what the blur preference blurs is left out."""

    def setUp(self):
        super().setUp()
        set_setting(self.user, "photos", "hide_sensitive", True)

    def test_a_photo_marked_sensitive_by_hand_leaves(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        mark_sensitive([photo.pk], True)

        self.assertEqual(type_counts(self.user, MINE), _counts())

    @detection_on
    def test_a_photo_the_detector_finds_sensitive_leaves(self):
        photo = library_photo(self.user, "red.jpg", RED, embed=False)
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        check_photo(photo)

        self.assertEqual(type_counts(self.user, MINE), _counts())

    def test_the_blur_level_decides_what_is_left_out(self):
        make_photo(self.user, "mild.jpg", _at(2024, 7, 14, 12), sensitive_level=2)
        set_setting(self.user, "core", "sensitive_blur", "standard")
        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))

        set_setting(self.user, "core", "sensitive_blur", "strict")

        self.assertEqual(type_counts(self.user, MINE), _counts())

    def test_turning_the_hide_preference_off_brings_them_back(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12), sensitive_level=MAX_LEVEL)
        self.assertEqual(type_counts(self.user, MINE), _counts())

        set_setting(self.user, "photos", "hide_sensitive", False)

        self.assertEqual(type_counts(self.user, MINE), _counts(photos=1))


class OtherPeoplesTreesTests(FiguresTestCase):
    """What other people share reaches the shared scope and "all" without
    moving any version of the user's: those are counted on each load."""

    def setUp(self):
        super().setUp()
        self.carol = User.objects.create_user(username="carol", password="p")

    def _share(self, name):
        photo = make_photo(self.carol, name, _at(2024, 7, 14, 12))
        share_file(
            photo,
            target_user=self.user,
            permission=FileShare.Permission.READ_ONLY,
            acting_user=self.carol,
        )

    def test_a_photo_shared_counts_at_once(self):
        self._share("a.jpg")
        self.assertEqual(type_counts(self.user, SHARED), _counts(photos=1))
        self.assertEqual(type_counts(self.user, ALL), _counts(photos=1))

        self._share("b.jpg")

        self.assertEqual(type_counts(self.user, SHARED), _counts(photos=2))
        self.assertEqual(type_counts(self.user, ALL), _counts(photos=2))
        self.assertEqual(capture_years(self.user, SHARED, UTC), [(2024, 2)])


class TimelineFiguresTests(FiguresTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def _load(self, url="/photos"):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response

    def test_the_timeline_counts_its_figures_once(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        counted = patch.object(
            library_figures,
            "media_type_counts",
            wraps=library_figures.media_type_counts,
        )

        with counted as counts:
            self._load()
            response = self._load()
            self.assertEqual(counts.call_count, 1)
            self.assertEqual(response.context["count_label"], "1 photo")

            make_photo(self.user, "b.jpg", _at(2024, 7, 15, 12))
            response = self._load()

        self.assertEqual(counts.call_count, 2)
        self.assertEqual(response.context["count_label"], "2 photos")

    def test_the_hidden_photos_are_counted_on_each_load(self):
        photo = make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        hide_files(self.user, [photo])

        with patch(
            "workspace.photos.ui.views.media_type_counts",
            wraps=library_figures.media_type_counts,
        ) as counts:
            self._load("/photos?hidden=1")
            self._load("/photos?hidden=1")

        self.assertEqual(counts.call_count, 2)

    def test_the_years_follow_the_users_time_zone(self):
        make_photo(self.user, "a.jpg", _at(2023, 12, 31, 20))

        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        tokyo = [year["label"] for year in self._load().context["years"]]
        set_setting(self.user, "core", "timezone", "America/Los_Angeles")
        los_angeles = [year["label"] for year in self._load().context["years"]]

        self.assertEqual(tokyo, ["2024"])
        self.assertEqual(los_angeles, ["2023"])

    def test_a_photo_uploaded_waits_then_counts_once_analyzed(self):
        self._load()
        photo = upload(self.user, "a.jpg")
        response = self._load()
        self.assertEqual(response.context["pending"], 1)
        self.assertTrue(response.context["view_empty"])

        analyze_media(File.objects.get(pk=photo.pk))

        response = self._load()
        self.assertEqual(response.context["pending"], 0)
        self.assertEqual(response.context["count_label"], "1 photo")
