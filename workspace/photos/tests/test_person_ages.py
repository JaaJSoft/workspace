"""A named person's age on their photos, counted from their contact's birthday."""

from datetime import UTC, date, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache

from workspace.files.models import File
from workspace.photos.models import Face, MediaItem
from workspace.photos.services.albums import create_album
from workspace.photos.services.timeline import encode_cursor
from workspace.users.services.settings import get_user_timezone, set_setting

from .test_people_naming_views import NamedPeopleTestCase

User = get_user_model()


def _taken(photo, when):
    MediaItem.objects.filter(file=photo).update(taken_at=when)


class PersonAgeTestCase(NamedPeopleTestCase):
    def setUp(self):
        super().setUp()
        self.contact.birthday = date(2023, 5, 14)
        self.contact.save(update_fields=["birthday"])
        _taken(self.photos["alice-1.png"], datetime(2026, 11, 10, 12, tzinfo=UTC))
        _taken(self.photos["alice-2.png"], datetime(2025, 3, 5, 12, tzinfo=UTC))

    def tearDown(self):
        cache.clear()


class TimelineAgeTests(PersonAgeTestCase):
    def _months(self, response):
        return [
            (entry["date"].strftime("%Y-%m"), entry["age"])
            for entry in response.context["entries"]
            if entry["kind"] == "month"
        ]

    def test_each_month_of_a_persons_page_says_how_old_they_were(self):
        response = self.client.get("/photos", {"person": str(self.contact.pk)})

        self.assertEqual(
            self._months(response),
            [("2026-11", "3 years"), ("2025-03", "21 months")],
        )
        self.assertContains(response, "21 months")

    def test_the_next_page_says_it_too(self):
        newest = File.objects.select_related("media_item").get(
            pk=self.photos["alice-1.png"].pk
        )

        response = self.client.get(
            "/photos/timeline",
            {"person": str(self.contact.pk), "cursor": encode_cursor(newest)},
        )

        self.assertEqual(self._months(response), [("2025-03", "21 months")])

    def test_no_age_without_a_birthday(self):
        self.contact.birthday = None
        self.contact.save(update_fields=["birthday"])

        response = self.client.get("/photos", {"person": str(self.contact.pk)})

        self.assertEqual(self._months(response), [("2026-11", None), ("2025-03", None)])
        self.assertNotContains(response, "data-age")

    def test_no_age_for_a_month_before_the_birth(self):
        _taken(self.photos["alice-2.png"], datetime(2023, 4, 30, 12, tzinfo=UTC))

        response = self.client.get("/photos", {"person": str(self.contact.pk)})

        self.assertEqual(self._months(response)[-1], ("2023-04", None))

    def test_no_age_on_the_library_nor_on_an_album(self):
        album = create_album(self.user, "Trip", files=[self.photos["alice-1.png"]])

        for path in ("/photos", f"/photos/albums/{album.pk}"):
            with self.subTest(path=path):
                self.assertNotContains(self.client.get(path), "data-age")


class FaceAgeApiTests(PersonAgeTestCase):
    def _age(self, name):
        response = self.client.get(
            "/api/v1/photos/faces", {"media": str(self.photos[name].pk)}
        )
        self.assertEqual(response.status_code, 200)
        return [face["person_age_months"] for face in response.json()]

    def test_a_named_face_says_how_old_its_person_was(self):
        self.assertEqual(self._age("alice-1.png"), [41])

    def test_nothing_for_an_unnamed_face_or_an_undated_photo(self):
        self.assertEqual(self._age("bob.png"), [None])
        self.assertEqual(self._age("pair.png"), [None, None])

    def test_nothing_before_the_birth(self):
        _taken(self.photos["alice-1.png"], datetime(2023, 5, 13, 12, tzinfo=UTC))

        self.assertEqual(self._age("alice-1.png"), [None])

    def test_nothing_for_a_contact_the_caller_no_longer_sees(self):
        # An age gives the birthday away: a contact out of reach names nobody.
        other = User.objects.create_user(username="eve", password="p")
        self.contact.owner = other
        self.contact.save(update_fields=["owner"])

        self.assertEqual(self._age("alice-1.png"), [None])

    def test_counted_on_the_day_the_photo_was_taken_where_the_caller_lives(self):
        # 23:30 in UTC on the eve of her third birthday is the next morning in Tokyo.
        _taken(self.photos["alice-1.png"], datetime(2026, 5, 13, 23, 30, tzinfo=UTC))

        self.assertEqual(self._age("alice-1.png"), [35])
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self.assertEqual(self._age("alice-1.png"), [36])

    def test_counted_on_the_last_day_for_a_photo_past_it(self):
        # Already the year 10000 in Tokyo.
        _taken(self.photos["alice-1.png"], datetime(9999, 12, 31, 23, 30, tzinfo=UTC))
        set_setting(self.user, "core", "timezone", "Asia/Tokyo")

        self.assertEqual(self._age("alice-1.png"), [(9999 - 2023) * 12 + 7])

    def test_the_callers_time_zone_is_read_once_per_answer(self):
        with patch(
            "workspace.photos.serializers.get_user_timezone", wraps=get_user_timezone
        ) as lookup:
            response = self.client.get("/api/v1/photos/faces")

        ages = [f["person_age_months"] for f in response.json()]
        self.assertEqual(sorted(a for a in ages if a is not None), [21, 41])
        self.assertEqual(lookup.call_count, 1)

    def test_a_correction_answers_the_age_too(self):
        face = Face.objects.get(file=self.photos["alice-1.png"])

        response = self.client.post(f"/api/v1/photos/faces/{face.pk}/confirm")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["person_age_months"], 41)
