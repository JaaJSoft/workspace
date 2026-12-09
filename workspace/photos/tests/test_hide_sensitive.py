"""The Hide preference: the Photos pages leave out what the blur preference blurs."""

import re
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.files.models import File
from workspace.files.sensitivity import MAX_LEVEL
from workspace.people.services.persons import create_person
from workspace.photos.models import Face, FaceCluster, MediaItem
from workspace.photos.queries import MINE, library_files, user_face_clusters
from workspace.photos.services.album_cards import album_cards
from workspace.photos.services.albums import add_items, create_album
from workspace.photos.services.face_corrections import start_cluster
from workspace.photos.services.face_grouping import cluster_owner
from workspace.photos.services.timeline import encode_cursor, with_timeline_fields
from workspace.users.services.settings import set_setting

from .faces import FacesTestMixin, faces_on, opt_in
from .images import ALICE, make_photo
from .test_face_api import library_photo

User = get_user_model()

# Blurred under the default preference (standard blurs from level 3 on).
BLURRED = 3
# Under it: blurred only by the high and strict preferences.
MILD = 2

map_on = override_settings(
    PHOTOS_MAP_TILE_URL="https://tiles.example.test/{z}/{x}/{y}.png",
    PHOTOS_MAP_TILE_URL_DARK="",
    PHOTOS_MAP_TILE_ATTRIBUTION="&copy; Example",
)


def _at(year, month, day):
    return timezone.make_aware(timezone.datetime(year, month, day, 12))


def hide_sensitive(user, on=True):
    set_setting(user, "photos", "hide_sensitive", on)


def set_blur(user, value):
    set_setting(user, "core", "sensitive_blur", value)


def tiles(response):
    """The names of the photo tiles *response* shows."""
    uuids = re.findall(r'data-uuid="([0-9a-f-]{36})"', response.content.decode())
    return set(File.objects.filter(pk__in=uuids).values_list("name", flat=True))


class SensitiveLibraryTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.clear = make_photo(self.user, "clear.jpg", _at(2024, 7, 14))
        self.mild = make_photo(
            self.user, "mild.jpg", _at(2024, 7, 13), sensitive_level=MILD
        )
        self.blurred = make_photo(
            self.user, "blurred.jpg", _at(2023, 7, 12), sensitive_level=BLURRED
        )

    def tearDown(self):
        cache.clear()


class WithBlurTests(SensitiveLibraryTestCase):
    def names(self, **kwargs):
        return set(
            library_files(self.user, MINE, **kwargs).values_list("name", flat=True)
        )

    def test_lists_everything_unless_asked(self):
        self.assertEqual(self.names(), {"clear.jpg", "mild.jpg", "blurred.jpg"})

    def test_leaves_out_what_the_preference_blurs(self):
        self.assertEqual(self.names(blurred=False), {"clear.jpg", "mild.jpg"})
        self.assertEqual(self.names(blurred=True), {"blurred.jpg"})

    def test_follows_the_level_the_user_chose(self):
        set_blur(self.user, "high")

        self.assertEqual(self.names(blurred=False), {"clear.jpg"})
        self.assertEqual(self.names(blurred=True), {"mild.jpg", "blurred.jpg"})

    def test_a_preference_that_blurs_nothing_leaves_nothing_out(self):
        set_blur(self.user, "off")

        self.assertEqual(
            self.names(blurred=False), {"clear.jpg", "mild.jpg", "blurred.jpg"}
        )
        self.assertEqual(self.names(blurred=True), set())


class HidePreferencePageTests(SensitiveLibraryTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_the_timeline_blurs_while_the_switch_is_off(self):
        response = self.client.get("/photos")

        self.assertEqual(tiles(response), {"clear.jpg", "mild.jpg", "blurred.jpg"})

    def test_the_timeline_leaves_out_what_is_blurred(self):
        hide_sensitive(self.user)

        response = self.client.get("/photos")

        self.assertEqual(tiles(response), {"clear.jpg", "mild.jpg"})
        self.assertEqual(response.context["count_label"], "2 photos")
        # The only photo of 2023 was the blurred one: its year goes too.
        self.assertEqual(
            [year["label"] for year in response.context["years"]], ["2024"]
        )

    def test_the_next_page_leaves_it_out_too(self):
        hide_sensitive(self.user)

        newest = with_timeline_fields(
            File.objects.filter(pk=self.clear.pk), self.user
        ).get()

        response = self.client.get(
            "/photos/timeline", {"cursor": encode_cursor(newest)}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(tiles(response), {"mild.jpg"})

    def test_no_view_lists_what_the_switch_hides(self):
        hide_sensitive(self.user)

        response = self.client.get("/photos", {"sensitive": "1"})

        self.assertEqual(tiles(response), {"clear.jpg", "mild.jpg"})
        self.assertNotContains(response, "sensitive=1")

    def test_a_preference_that_blurs_nothing_hides_nothing(self):
        hide_sensitive(self.user)
        set_blur(self.user, "off")

        response = self.client.get("/photos")

        self.assertEqual(tiles(response), {"clear.jpg", "mild.jpg", "blurred.jpg"})

    def test_the_preference_sits_under_the_blur_level_of_photos_alone(self):
        photos = self.client.get("/photos")
        files = self.client.get("/files")

        self.assertContains(photos, 'data-testid="sensitive-blur-prefs"')
        self.assertContains(photos, 'data-testid="photos-pref-hide-sensitive"')
        self.assertContains(files, 'data-testid="sensitive-blur-prefs"')
        self.assertNotContains(files, 'data-testid="photos-pref-hide-sensitive"')

    def test_a_photo_marked_by_hand_leaves_the_timeline(self):
        hide_sensitive(self.user)
        MediaItem.objects.filter(file=self.clear).update(
            sensitive_level=MAX_LEVEL, sensitive_by_user=True
        )

        response = self.client.get("/photos")

        self.assertEqual(tiles(response), {"mild.jpg"})


class HidePreferenceAlbumTests(SensitiveLibraryTestCase):
    def setUp(self):
        super().setUp()
        self.album = create_album(self.user, "Trip")
        add_items(self.album, [self.clear], added_by=self.user)
        # Added last: the cover while nothing is chosen.
        add_items(self.album, [self.blurred], added_by=self.user)
        self.client.force_login(self.user)

    def test_the_card_counts_and_covers_without_what_is_blurred(self):
        (card,) = album_cards(self.user, [self.album], blurred=False)

        self.assertEqual(card.count, 1)
        self.assertEqual(card.cover.pk, self.clear.pk)

    def test_a_chosen_cover_that_is_blurred_gives_way(self):
        self.album.cover = self.blurred
        self.album.save(update_fields=["cover"])

        (card,) = album_cards(self.user, [self.album], blurred=False)

        self.assertEqual(card.cover.pk, self.clear.pk)

    def test_the_album_page_leaves_it_out(self):
        hide_sensitive(self.user)

        response = self.client.get(f"/photos/albums/{self.album.uuid}")

        self.assertEqual(tiles(response), {"clear.jpg"})
        self.assertEqual(response.context["count_label"], "1 photo")
        (item,) = response.context["albums"]
        self.assertEqual(item["card"].count, 1)

    def test_the_album_page_blurs_while_the_switch_is_off(self):
        response = self.client.get(f"/photos/albums/{self.album.uuid}")

        self.assertEqual(response.context["count_label"], "2 photos")


@map_on
class HidePreferenceMapTests(SensitiveLibraryTestCase):
    def setUp(self):
        super().setUp()
        MediaItem.objects.update(latitude=48.85, longitude=2.35)
        set_setting(self.user, "photos", "show_map", True)
        self.client.force_login(self.user)

    def points_url(self):
        response = self.client.get("/photos/map")
        return response.context["map_config"]["pointsUrl"], response

    def test_the_points_request_asks_to_leave_it_out(self):
        hide_sensitive(self.user)

        url, response = self.points_url()

        self.assertEqual(parse_qs(urlsplit(url).query).get("blurred"), ["false"])
        self.assertEqual(response.context["count_label"], "2 photos")
        points = self.client.get(url).json()["points"]
        self.assertNotIn(str(self.blurred.uuid), [point[0] for point in points])
        self.assertEqual(len(points), 2)

    def test_the_points_request_lists_everything_while_the_switch_is_off(self):
        url, _response = self.points_url()

        self.assertNotIn("blurred", parse_qs(urlsplit(url).query))

    def test_the_grid_beside_the_map_leaves_it_out(self):
        hide_sensitive(self.user)

        response = self.client.get(
            "/photos/map/photos", {"bbox": "0,40,10,50", "scope": "mine", "type": "all"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, str(self.blurred.uuid))
        self.assertContains(response, str(self.clear.uuid))


class BlurredFilterApiTests(SensitiveLibraryTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def names(self, **params):
        response = self.client.get("/api/v1/photos/media", params)
        self.assertEqual(response.status_code, 200)
        return {media["name"] for media in response.json()}

    def test_lists_everything_without_the_filter(self):
        self.assertEqual(self.names(), {"clear.jpg", "mild.jpg", "blurred.jpg"})

    def test_false_leaves_out_and_true_keeps_alone_what_is_blurred(self):
        self.assertEqual(self.names(blurred="false"), {"clear.jpg", "mild.jpg"})
        self.assertEqual(self.names(blurred="true"), {"blurred.jpg"})

    def test_reads_the_callers_own_preference(self):
        set_blur(self.user, "high")

        self.assertEqual(self.names(blurred="true"), {"mild.jpg", "blurred.jpg"})

    def test_does_not_follow_the_hide_switch(self):
        hide_sensitive(self.user)

        self.assertEqual(self.names(), {"clear.jpg", "mild.jpg", "blurred.jpg"})

    def test_a_malformed_value_is_refused(self):
        response = self.client.get("/api/v1/photos/media", {"blurred": "maybe"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("blurred", response.json())

    def test_each_photo_says_whether_it_is_blurred(self):
        set_blur(self.user, "high")

        response = self.client.get("/api/v1/photos/media")

        self.assertEqual(
            {media["name"]: media["is_blurred"] for media in response.json()},
            {"clear.jpg": False, "mild.jpg": True, "blurred.jpg": True},
        )
        detail = self.client.get(f"/api/v1/photos/media/{self.clear.uuid}").json()
        self.assertFalse(detail["is_blurred"])


@faces_on
class HidePreferencePeopleTests(FacesTestMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")
        self.client.force_login(self.user)
        opt_in(self.user)
        self.first = library_photo(self.user, "alice-1.png", (ALICE, (40, 50, 100)))
        self.second = library_photo(self.user, "alice-2.png", (ALICE, (200, 80, 90)))
        cluster_owner(self.user.pk)
        MediaItem.objects.filter(file=self.second).update(sensitive_level=MAX_LEVEL)
        self.cluster = FaceCluster.objects.get(faces__file=self.first)

    def test_counts_photos_without_what_is_blurred(self):
        (cluster,) = user_face_clusters(self.user, blurred=False)

        self.assertEqual(cluster.photo_count, 1)

    def test_the_people_page_counts_as_the_switch_says(self):
        before = self.client.get("/photos/people")
        hide_sensitive(self.user)
        after = self.client.get("/photos/people")

        (card,) = before.context["unnamed"]
        self.assertEqual(card["photo_count"], 2)
        (card,) = after.context["unnamed"]
        self.assertEqual(card["photo_count"], 1)

    def test_someone_seen_only_in_blurred_photos_leaves_the_page(self):
        MediaItem.objects.filter(file=self.first).update(sensitive_level=MAX_LEVEL)
        hide_sensitive(self.user)

        response = self.client.get("/photos/people")

        self.assertEqual(response.context["unnamed"], [])

    def name_both_looks(self):
        """Alice in two clusters: the clear photo's, and the blurred one's."""
        alice = create_person(owner=self.user, display_name="Alice")
        FaceCluster.objects.filter(pk=self.cluster.pk).update(person=alice)
        return start_cluster(Face.objects.get(file=self.second), alice)

    def test_a_persons_card_keeps_the_clusters_seen_only_in_blurred_photos(self):
        # Its menu renames and merges every cluster it holds: one left out
        # would keep the old name, and show again once Hide is off.
        blurred_only = self.name_both_looks()
        hide_sensitive(self.user)

        response = self.client.get("/photos/people")

        (card,) = response.context["named"]
        self.assertEqual(
            set(card["clusters"]), {str(self.cluster.pk), str(blurred_only.pk)}
        )
        self.assertEqual(card["photo_count"], 1)

    def test_a_person_seen_only_in_blurred_photos_leaves_the_page(self):
        self.name_both_looks()
        MediaItem.objects.filter(file=self.first).update(sensitive_level=MAX_LEVEL)
        hide_sensitive(self.user)

        response = self.client.get("/photos/people")

        self.assertEqual(response.context["named"], [])
        self.assertEqual(response.context["people_count"], 0)
