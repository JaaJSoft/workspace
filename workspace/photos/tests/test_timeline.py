from datetime import UTC, date, datetime, timedelta
from functools import partial
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from workspace.files.models import File, FileShare
from workspace.files.services import tree
from workspace.photos.models import MediaItem
from workspace.photos.queries import MINE, in_capture_order, library_files
from workspace.photos.services.timeline import (
    START,
    YEARS_COMPARED,
    Position,
    encode_cursor,
    encode_recent_cursor,
    library_counts,
    mark_tile_actions,
    newer_page,
    parse_cursor,
    parse_date_position,
    parse_recent_cursor,
    recent_page,
    recent_span,
    timeline_page,
    timeline_span,
    with_timeline_fields,
)

from .images import make_photo, make_video
from .plans import plans

User = get_user_model()
PARIS = ZoneInfo("Europe/Paris")
TOKYO = ZoneInfo("Asia/Tokyo")
NEW_YORK = ZoneInfo("America/New_York")
_TICK = timedelta(microseconds=1)
LOS_ANGELES = ZoneInfo("America/Los_Angeles")
AUCKLAND = ZoneInfo("Pacific/Auckland")


def _at(*args):
    return datetime(*args, tzinfo=UTC)


def _shape(entries):
    """Entries as short strings: '#2024-07' month, '2024-07-14' day (prefixed
    '+' when it continues a previous page's day) followed by its photos, 'U'
    for the Undated header, or an undated photo's name."""
    out = []
    for entry in entries:
        if entry["kind"] == "month":
            out.append(f"#{entry['date']:%Y-%m}")
        elif entry["kind"] == "day":
            prefix = "+" if entry["continued"] else ""
            out.append(prefix + entry["date"].isoformat())
            out.extend(f.name for f in entry["photos"])
        elif entry["kind"] == "undated":
            out.append("U")
        else:
            out.append(entry["file"].name)
    return out


class TimelineTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="p")

    def _files(self):
        return library_files(self.user)

    def _tiles(self, files):
        return with_timeline_fields(files, self.user)

    def _page(self, position=START, tz=UTC, page_size=None):
        return timeline_page(
            self._files(), position, tz, self._tiles, page_size=page_size
        )

    def _undated(self, name, created_at):
        f = make_photo(self.user, name, None)
        File.objects.filter(pk=f.pk).update(created_at=created_at)
        return f


class TimelineOrderTests(TimelineTestCase):
    def test_grouped_by_month_then_day_newest_first(self):
        make_photo(self.user, "jul14-morning.jpg", _at(2024, 7, 14, 9))
        make_photo(self.user, "jul14-evening.jpg", _at(2024, 7, 14, 20))
        make_photo(self.user, "jul02.jpg", _at(2024, 7, 2, 12))
        make_photo(self.user, "jun30.jpg", _at(2024, 6, 30, 12))

        page = self._page()

        self.assertEqual(
            _shape(page.entries),
            [
                "#2024-07",
                "2024-07-14",
                "jul14-evening.jpg",
                "jul14-morning.jpg",
                "2024-07-02",
                "jul02.jpg",
                "#2024-06",
                "2024-06-30",
                "jun30.jpg",
            ],
        )
        self.assertIsNone(page.next_cursor)

    def test_undated_bucket_comes_last_by_upload_date(self):
        make_photo(self.user, "dated.jpg", _at(2020, 1, 1, 12))
        self._undated("older-upload.jpg", _at(2025, 1, 1))
        self._undated("newer-upload.jpg", _at(2025, 6, 1))

        self.assertEqual(
            _shape(self._page().entries),
            [
                "#2020-01",
                "2020-01-01",
                "dated.jpg",
                "U",
                "newer-upload.jpg",
                "older-upload.jpg",
            ],
        )

    def test_days_are_the_viewers_local_days(self):
        # 22:30 UTC on the 14th is 00:30 on the 15th in Paris.
        make_photo(self.user, "late.jpg", _at(2024, 7, 14, 22, 30))

        self.assertEqual(
            _shape(self._page(tz=PARIS).entries), ["#2024-07", "2024-07-15", "late.jpg"]
        )
        self.assertEqual(
            _shape(self._page(tz=UTC).entries), ["#2024-07", "2024-07-14", "late.jpg"]
        )


class CalendarEdgeTests(TimelineTestCase):
    """An instant on the first or the last day of the calendar can fall past
    it in the viewer's zone, where no date holds it: EXIF takes 9999:12:31,
    and 23:30 UTC that day is already the year 10000 in Tokyo. Such a photo
    is filed on that edge day."""

    def test_a_photo_past_the_last_day_is_filed_on_it(self):
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))
        make_photo(self.user, "older.jpg", _at(2024, 7, 14, 12))

        self.assertEqual(
            _shape(self._page(tz=TOKYO).entries),
            [
                "#9999-12",
                "9999-12-31",
                "clock.jpg",
                "#2024-07",
                "2024-07-14",
                "older.jpg",
            ],
        )

    def test_a_page_cut_past_the_last_day_runs_on_to_its_end(self):
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))
        # 18:00 on 9999-12-31 in Tokyo: the same day, read as such.
        make_photo(self.user, "evening.jpg", _at(9999, 12, 31, 9))

        page = self._page(tz=TOKYO, page_size=1)

        self.assertEqual(
            _shape(page.entries),
            ["#9999-12", "9999-12-31", "clock.jpg", "evening.jpg"],
        )
        self.assertIsNone(page.next_cursor)

    def test_the_page_after_it_opens_below_its_day(self):
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))
        make_photo(self.user, "older.jpg", _at(2024, 7, 14, 12))

        first = self._page(tz=TOKYO, page_size=1)
        second = self._page(parse_cursor(first.next_cursor), tz=TOKYO, page_size=1)

        self.assertEqual(
            _shape(second.entries), ["#2024-07", "2024-07-14", "older.jpg"]
        )

    def test_a_photo_before_the_first_day_is_filed_on_it(self):
        # Still 0000-12-31 in New York, the day before the first one.
        make_photo(self.user, "first-a.jpg", _at(1, 1, 1, 2))
        make_photo(self.user, "first-b.jpg", _at(1, 1, 1, 3))

        page = self._page(tz=NEW_YORK, page_size=1)

        self.assertEqual(
            _shape(page.entries),
            ["#0001-01", "0001-01-01", "first-b.jpg", "first-a.jpg"],
        )

    def test_the_last_day_reads_up_past_its_end(self):
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))
        below = make_photo(self.user, "below.jpg", _at(2024, 7, 14, 12))

        page = newer_page(
            self._files(), parse_cursor(encode_cursor(below)), TOKYO, self._tiles
        )

        self.assertEqual(_shape(page.entries), ["#9999-12", "9999-12-31", "clock.jpg"])


class TimelinePaginationTests(TimelineTestCase):
    def _walk(self, page_size):
        """Every page's shape, following next_cursor to the end."""
        pages = []
        position = START
        while True:
            page = self._page(position, page_size=page_size)
            pages.append(_shape(page.entries))
            if page.next_cursor is None:
                return pages
            position = parse_cursor(page.next_cursor)

    def test_a_page_runs_on_to_the_end_of_its_last_day(self):
        for hour in (9, 12, 15):
            make_photo(self.user, f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
        make_photo(self.user, "jul13.jpg", _at(2024, 7, 13, 12))

        self.assertEqual(
            self._walk(page_size=2),
            [
                [
                    "#2024-07",
                    "2024-07-14",
                    "jul14-15.jpg",
                    "jul14-12.jpg",
                    "jul14-9.jpg",
                ],
                ["2024-07-13", "jul13.jpg"],
            ],
        )

    def test_the_day_is_taken_in_the_viewers_timezone(self):
        # 22:30 UTC on the 13th is already the 14th in Paris.
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2024, 7, 13, 22, 30))

        page = self._page(tz=PARIS, page_size=1)

        self.assertEqual(
            _shape(page.entries), ["#2024-07", "2024-07-14", "a.jpg", "b.jpg"]
        )
        self.assertIsNone(page.next_cursor)

    def test_a_day_past_the_overflow_is_cut_and_continues_unlabelled(self):
        for hour in (6, 9, 12, 15):
            make_photo(self.user, f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
        make_photo(self.user, "jul13.jpg", _at(2024, 7, 13, 12))

        with patch("workspace.photos.services.timeline.DAY_OVERFLOW", 1):
            pages = self._walk(page_size=2)

        self.assertEqual(
            pages,
            [
                [
                    "#2024-07",
                    "2024-07-14",
                    "jul14-15.jpg",
                    "jul14-12.jpg",
                    "jul14-9.jpg",
                ],
                ["+2024-07-14", "jul14-6.jpg", "2024-07-13", "jul13.jpg"],
            ],
        )

    def test_the_undated_header_is_not_repeated(self):
        make_photo(self.user, "dated.jpg", _at(2020, 1, 1, 12))
        for day in (1, 2, 3):
            self._undated(f"u{day}.jpg", _at(2025, 1, day))

        self.assertEqual(
            self._walk(page_size=2),
            [
                ["#2020-01", "2020-01-01", "dated.jpg", "U", "u3.jpg"],
                ["u2.jpg", "u1.jpg"],
            ],
        )

    def test_a_page_ending_on_the_last_dated_photo_leads_to_the_undated_bucket(self):
        make_photo(self.user, "a.jpg", _at(2020, 1, 2, 12))
        make_photo(self.user, "b.jpg", _at(2020, 1, 1, 12))
        self._undated("u.jpg", _at(2025, 1, 1))

        self.assertEqual(
            self._walk(page_size=2),
            [
                ["#2020-01", "2020-01-02", "a.jpg", "2020-01-01", "b.jpg"],
                ["U", "u.jpg"],
            ],
        )

    def test_same_instant_photos_are_neither_repeated_nor_skipped(self):
        burst = [
            make_photo(self.user, f"burst{i}.jpg", _at(2024, 7, 14, 12))
            for i in range(5)
        ]

        with patch("workspace.photos.services.timeline.DAY_OVERFLOW", 1):
            seen = [
                name
                for page in self._walk(page_size=2)
                for name in page
                if name.endswith(".jpg")
            ]

        self.assertEqual(sorted(seen), sorted(f.name for f in burst))

    def test_an_upload_during_scrolling_does_not_shift_the_next_page(self):
        for day in (14, 13, 12):
            make_photo(self.user, f"d{day}.jpg", _at(2024, 7, day, 12))
        first = self._page(page_size=1)

        make_photo(self.user, "new.jpg", _at(2024, 7, 15, 12))
        second = self._page(parse_cursor(first.next_cursor), page_size=1)

        self.assertEqual(_shape(second.entries), ["2024-07-13", "d13.jpg"])

    def test_an_exact_last_page_has_no_cursor(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2024, 7, 13, 12))

        self.assertIsNone(self._page(page_size=2).next_cursor)

    def test_empty_library(self):
        page = self._page()

        self.assertEqual((page.entries, page.next_cursor), ([], None))


class DatePositionTests(TimelineTestCase):
    def setUp(self):
        super().setUp()
        make_photo(self.user, "aug.jpg", _at(2024, 8, 1, 12))
        make_photo(self.user, "jul14.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "jul02.jpg", _at(2024, 7, 2, 12))
        make_photo(self.user, "2023.jpg", _at(2023, 5, 5, 12))
        self._undated("undated.jpg", _at(2025, 1, 1))

    def _names(self, raw):
        page = self._page(parse_date_position(raw, UTC))
        return [n for n in _shape(page.entries) if n.endswith(".jpg")]

    def test_a_day_opens_on_that_day(self):
        self.assertEqual(
            self._names("2024-07-14"),
            ["jul14.jpg", "jul02.jpg", "2023.jpg", "undated.jpg"],
        )

    def test_a_month_opens_on_that_month(self):
        self.assertEqual(
            self._names("2024-07"),
            ["jul14.jpg", "jul02.jpg", "2023.jpg", "undated.jpg"],
        )

    def test_a_year_opens_on_that_year(self):
        self.assertEqual(self._names("2023"), ["2023.jpg", "undated.jpg"])

    def test_undated_opens_the_undated_bucket(self):
        self.assertEqual(self._names("undated"), ["undated.jpg"])

    def test_a_period_running_to_the_end_of_the_calendar_opens_at_the_top(self):
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))

        for raw in ("9999", "9999-12", "9999-12-31"):
            with self.subTest(raw=raw):
                position = parse_date_position(raw, TOKYO)

                self.assertEqual(position, START)
                self.assertEqual(
                    _shape(self._page(position, tz=TOKYO).entries)[:3],
                    ["#9999-12", "9999-12-31", "clock.jpg"],
                )

    def test_a_date_opens_with_its_headers(self):
        page = self._page(parse_date_position("2024-07-02", UTC))

        self.assertEqual(
            _shape(page.entries)[:3], ["#2024-07", "2024-07-02", "jul02.jpg"]
        )


class NewerPageTests(TimelineTestCase):
    """Scrolling up a timeline opened on a date: the pages above it."""

    def _newer(self, cursor, page_size=None, tz=UTC):
        return newer_page(
            self._files(), parse_cursor(cursor), tz, self._tiles, page_size=page_size
        )

    def _walk_up(self, raw, page_size=None):
        """The shapes of the pages above the date *raw*, nearest first."""
        page = self._page(parse_date_position(raw, UTC), page_size=page_size)
        pages = []
        while page.previous_cursor:
            page = self._newer(page.previous_cursor, page_size=page_size)
            pages.append(_shape(page.entries))
        return pages

    def test_a_date_leads_up_to_the_newer_photos(self):
        make_photo(self.user, "aug.jpg", _at(2024, 8, 1, 12))
        make_photo(self.user, "jul14.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "2023.jpg", _at(2023, 5, 5, 12))

        self.assertEqual(
            self._walk_up("2023"),
            [
                [
                    "#2024-08",
                    "2024-08-01",
                    "aug.jpg",
                    "#2024-07",
                    "2024-07-14",
                    "jul14.jpg",
                ]
            ],
        )

    def test_pages_up_are_cut_on_days_and_meet_without_a_gap(self):
        for hour in (9, 12, 15):
            make_photo(self.user, f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
        make_photo(self.user, "jul13.jpg", _at(2024, 7, 13, 12))
        make_photo(self.user, "jul12.jpg", _at(2024, 7, 12, 12))
        make_photo(self.user, "jun.jpg", _at(2024, 6, 1, 12))

        self.assertEqual(
            self._walk_up("2024-06", page_size=2),
            [
                [
                    "#2024-07",
                    "2024-07-13",
                    "jul13.jpg",
                    "2024-07-12",
                    "jul12.jpg",
                ],
                [
                    "#2024-07",
                    "2024-07-14",
                    "jul14-15.jpg",
                    "jul14-12.jpg",
                    "jul14-9.jpg",
                ],
            ],
        )

    def test_the_day_is_taken_in_the_viewers_timezone(self):
        # 22:30 UTC on the 13th is already the 14th in Paris.
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2024, 7, 13, 22, 30))
        below = make_photo(self.user, "c.jpg", _at(2024, 7, 1, 12))

        page = self._newer(encode_cursor(below), page_size=1, tz=PARIS)

        self.assertEqual(
            _shape(page.entries), ["#2024-07", "2024-07-14", "a.jpg", "b.jpg"]
        )
        self.assertIsNone(page.previous_cursor)

    def test_undated_leads_up_to_the_oldest_dated_photos(self):
        make_photo(self.user, "new.jpg", _at(2024, 8, 1, 12))
        make_photo(self.user, "old.jpg", _at(2020, 1, 1, 12))
        self._undated("u.jpg", _at(2025, 1, 1))

        self.assertEqual(
            self._walk_up("undated", page_size=1),
            [
                ["#2020-01", "2020-01-01", "old.jpg"],
                ["#2024-08", "2024-08-01", "new.jpg"],
            ],
        )

    def test_the_last_representable_day_reads_up(self):
        # EXIF takes 9999:12:31: the day after it is past what a date holds.
        make_photo(self.user, "last-a.jpg", _at(9999, 12, 31, 9))
        make_photo(self.user, "last-b.jpg", _at(9999, 12, 31, 12))
        below = make_photo(self.user, "below.jpg", _at(2024, 7, 14, 12))

        page = self._newer(encode_cursor(below), page_size=1)

        self.assertEqual(
            _shape(page.entries),
            ["#9999-12", "9999-12-31", "last-b.jpg", "last-a.jpg"],
        )
        self.assertIsNone(page.previous_cursor)

    def test_a_date_past_the_last_day_does_not_stop_the_day_below_it(self):
        # 23:00 UTC on 9999-12-31 is past the last day a date holds in Paris:
        # the page below it reads up to it without turning it into a day.
        make_photo(self.user, "beyond.jpg", _at(9999, 12, 31, 23))
        make_photo(self.user, "jul14.jpg", _at(2024, 7, 14, 12))
        below = make_photo(self.user, "below.jpg", _at(2024, 7, 13, 12))

        page = self._newer(encode_cursor(below), page_size=1, tz=PARIS)

        self.assertEqual([f.name for f in page.photos], ["jul14.jpg"])

    def test_same_instant_photos_are_neither_repeated_nor_skipped(self):
        burst = [
            make_photo(self.user, f"burst{i}.jpg", _at(2024, 7, 14, 12))
            for i in range(5)
        ]
        in_order = sorted(burst, key=lambda f: f.uuid, reverse=True)

        with patch("workspace.photos.services.timeline.DAY_OVERFLOW", 1):
            page = self._newer(encode_cursor(in_order[-1]), page_size=1)
            seen = [f.name for f in page.photos]
            while page.previous_cursor:
                page = self._newer(page.previous_cursor, page_size=1)
                seen = [f.name for f in page.photos] + seen

        self.assertEqual(seen, [f.name for f in in_order[:-1]])

    def test_the_start_and_its_next_pages_have_nothing_above(self):
        for day in (14, 13, 12):
            make_photo(self.user, f"d{day}.jpg", _at(2024, 7, day, 12))
        first = self._page(page_size=1)
        second = self._page(parse_cursor(first.next_cursor), page_size=1)

        self.assertIsNone(first.previous_cursor)
        self.assertIsNone(second.previous_cursor)

    def test_the_newest_date_has_nothing_above(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2023, 7, 14, 12))

        self.assertIsNone(self._page(parse_date_position("2024", UTC)).previous_cursor)
        self.assertIsNotNone(
            self._page(parse_date_position("2023", UTC)).previous_cursor
        )


class RecentPageTests(TimelineTestCase):
    def _uploaded(self, name, created_at, taken_at=None):
        f = make_photo(self.user, name, taken_at)
        File.objects.filter(pk=f.pk).update(created_at=created_at)
        return f

    def _recent(self, position=START, tz=UTC, page_size=None):
        return recent_page(
            self._files(), position, tz, self._tiles, page_size=page_size
        )

    def _walk(self, page_size):
        pages = []
        position = START
        while True:
            page = self._recent(position, page_size=page_size)
            pages.append(_shape(page.entries))
            if page.next_cursor is None:
                return pages
            position = parse_recent_cursor(page.next_cursor)

    def test_by_upload_day_newest_first_whatever_the_capture_date(self):
        self._uploaded("old-trip.jpg", _at(2026, 12, 6, 9), _at(2009, 8, 1, 12))
        self._uploaded("screenshot.png", _at(2026, 12, 6, 10))
        self._uploaded("yesterday.jpg", _at(2026, 12, 5, 18), _at(2026, 12, 5, 17))
        self._uploaded("last-month.jpg", _at(2026, 11, 20, 8), _at(2026, 12, 1, 12))

        page = self._recent()

        self.assertEqual(
            _shape(page.entries),
            [
                "#2026-12",
                "2026-12-06",
                "screenshot.png",
                "old-trip.jpg",
                "2026-12-05",
                "yesterday.jpg",
                "#2026-11",
                "2026-11-20",
                "last-month.jpg",
            ],
        )
        self.assertIsNone(page.next_cursor)

    def test_days_are_the_viewers_local_days(self):
        # 23:30 UTC on the 5th is 00:30 on the 6th in Paris.
        self._uploaded("late.jpg", _at(2026, 12, 5, 23, 30), _at(2001, 1, 1, 12))

        self.assertEqual(
            _shape(self._recent(tz=PARIS).entries),
            ["#2026-12", "2026-12-06", "late.jpg"],
        )
        self.assertEqual(
            _shape(self._recent(tz=UTC).entries),
            ["#2026-12", "2026-12-05", "late.jpg"],
        )

    def test_a_page_runs_on_to_the_end_of_its_last_day(self):
        for hour in (12, 11, 10):
            self._uploaded(f"d6-{hour}.jpg", _at(2026, 12, 6, hour))
        self._uploaded("d5.jpg", _at(2026, 12, 5, 12))

        self.assertEqual(
            self._walk(page_size=2),
            [
                ["#2026-12", "2026-12-06", "d6-12.jpg", "d6-11.jpg", "d6-10.jpg"],
                ["2026-12-05", "d5.jpg"],
            ],
        )

    def test_same_instant_uploads_are_neither_repeated_nor_skipped(self):
        same = _at(2026, 12, 6, 12)
        photos = [self._uploaded(f"burst{i}.jpg", same) for i in range(5)]
        with patch("workspace.photos.services.timeline.DAY_OVERFLOW", 1):
            pages = self._walk(page_size=2)

        names = [n for page in pages for n in page if n.endswith(".jpg")]
        self.assertCountEqual(names, [f.name for f in photos])
        self.assertEqual(len(names), len(set(names)))

    def test_an_upload_during_scrolling_does_not_shift_the_next_page(self):
        for day in (6, 5, 4):
            self._uploaded(f"d{day}.jpg", _at(2026, 12, day, 12))
        first = self._recent(page_size=1)

        self._uploaded("just-now.jpg", _at(2026, 12, 7, 12))
        second = self._recent(parse_recent_cursor(first.next_cursor), page_size=1)

        self.assertEqual(_shape(second.entries), ["2026-12-05", "d5.jpg"])

    def test_cursor_round_trip(self):
        f = self._uploaded("a.jpg", _at(2026, 12, 6, 12, 0, 0, 123456))
        f = self._files().get(pk=f.pk)

        position = parse_recent_cursor(encode_recent_cursor(f))

        self.assertEqual(position, Position(before=f.created_at, after_uuid=f.uuid))

    def test_cursors_of_the_two_orders_are_not_interchangeable(self):
        f = self._files().get(pk=self._uploaded("a.jpg", _at(2026, 12, 6, 12)).pk)

        with self.assertRaises(ValueError):
            parse_recent_cursor(encode_cursor(f))
        with self.assertRaises(ValueError):
            parse_cursor(encode_recent_cursor(f))

    def test_empty_library(self):
        page = self._recent()

        self.assertEqual(page.entries, [])
        self.assertIsNone(page.next_cursor)


class SpanTests(TimelineTestCase):
    """A span is the photos between two photos of the timeline, both
    included: what a row that left the screen held, read again."""

    def setUp(self):
        super().setUp()
        self.aug = make_photo(self.user, "aug.jpg", _at(2024, 8, 1, 12))
        self.jul14 = [
            make_photo(self.user, f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
            for hour in (15, 12, 9)
        ]
        self.jul02 = make_photo(self.user, "jul02.jpg", _at(2024, 7, 2, 12))
        self.jun = make_photo(self.user, "jun.jpg", _at(2024, 6, 30, 12))
        self.newer_upload = self._undated("u-new.jpg", _at(2025, 6, 1))
        self.older_upload = self._undated("u-old.jpg", _at(2025, 1, 1))

    def _cursor(self, photo):
        # As its tile carried it: read from the row, whose upload date a
        # fixture may have moved since.
        row = File.objects.select_related("media_item").get(pk=photo.pk)
        return parse_cursor(encode_cursor(row))

    def _span(self, first, last, follows=None, tz=UTC):
        return timeline_span(
            self._files(),
            self._cursor(first),
            self._cursor(last),
            tz,
            self._tiles,
            follows=self._cursor(follows) if follows else None,
        )

    def test_every_photo_of_a_page_carries_its_cursor(self):
        down = self._page(page_size=2)
        up = newer_page(
            self._files(), self._cursor(self.jun), UTC, self._tiles, page_size=2
        )
        recent = recent_page(self._files(), START, UTC, self._tiles, page_size=2)

        for page, encode in (
            (down, encode_cursor),
            (up, encode_cursor),
            (recent, encode_recent_cursor),
        ):
            self.assertTrue(page.photos)
            self.assertEqual(
                [photo.cursor for photo in page.photos],
                [encode(photo) for photo in page.photos],
            )

    def test_the_photos_between_its_two_ends_under_headers_of_its_own(self):
        span = self._span(self.jul14[1], self.jul02)

        self.assertEqual(
            _shape(span.entries),
            [
                "#2024-07",
                "2024-07-14",
                "jul14-12.jpg",
                "jul14-9.jpg",
                "2024-07-02",
                "jul02.jpg",
            ],
        )
        self.assertEqual(
            [photo.cursor for photo in span.photos],
            [encode_cursor(photo) for photo in span.photos],
        )
        self.assertIsNone(span.next_cursor)
        self.assertIsNone(span.previous_cursor)
        self.assertIsNone(span.rest)

    def test_one_photo_is_a_span(self):
        span = self._span(self.jul02, self.jul02)

        self.assertEqual([photo.name for photo in span.photos], ["jul02.jpg"])

    def test_headers_are_decided_against_the_photo_it_follows(self):
        # The day goes on from the photo before it: no month, no day title.
        same_day = self._span(self.jul14[1], self.jul02, follows=self.jul14[0])
        other_month = self._span(self.jul14[0], self.jul14[0], follows=self.aug)

        self.assertEqual(
            _shape(same_day.entries),
            ["+2024-07-14", "jul14-12.jpg", "jul14-9.jpg", "2024-07-02", "jul02.jpg"],
        )
        self.assertEqual(
            _shape(other_month.entries), ["#2024-07", "2024-07-14", "jul14-15.jpg"]
        )

    def test_the_day_it_follows_is_the_viewers(self):
        # 21:30 and 22:30 UTC on the 14th: one day in UTC, two in Paris,
        # where the second is already the 15th.
        evening = make_photo(self.user, "evening.jpg", _at(2024, 9, 14, 21, 30))
        night = make_photo(self.user, "night.jpg", _at(2024, 9, 14, 22, 30))

        in_utc = self._span(evening, evening, follows=night)
        in_paris = self._span(evening, evening, follows=night, tz=PARIS)

        self.assertEqual(_shape(in_utc.entries), ["+2024-09-14", "evening.jpg"])
        self.assertEqual(_shape(in_paris.entries), ["2024-09-14", "evening.jpg"])

    def test_it_runs_on_into_the_undated_bucket(self):
        span = self._span(self.jun, self.newer_upload, follows=self.jul02)

        self.assertEqual(
            _shape(span.entries),
            ["#2024-06", "2024-06-30", "jun.jpg", "U", "u-new.jpg"],
        )

    def test_inside_the_undated_bucket_the_header_is_not_repeated(self):
        following = self._span(
            self.older_upload, self.older_upload, follows=self.newer_upload
        )
        opening = self._span(self.newer_upload, self.older_upload)

        self.assertEqual(_shape(following.entries), ["u-old.jpg"])
        self.assertEqual(_shape(opening.entries), ["U", "u-new.jpg", "u-old.jpg"])

    def test_ends_taken_at_the_same_instant_are_cut_on_the_photo(self):
        burst = [
            make_photo(self.user, f"burst{i}.jpg", _at(2024, 5, 1, 12))
            for i in range(5)
        ]
        in_order = sorted(burst, key=lambda f: f.uuid, reverse=True)

        span = self._span(in_order[1], in_order[3])

        self.assertEqual(
            [photo.name for photo in span.photos], [f.name for f in in_order[1:4]]
        )

    def test_an_end_that_left_the_library_still_bounds_it(self):
        first, last = self._cursor(self.jul14[1]), self._cursor(self.jul02)
        File.objects.filter(pk__in=[self.jul14[1].pk, self.jul02.pk]).update(
            deleted_at=_at(2026, 12, 1)
        )

        span = timeline_span(self._files(), first, last, UTC, self._tiles)

        self.assertEqual([photo.name for photo in span.photos], ["jul14-9.jpg"])

    @patch("workspace.photos.services.timeline.SPAN_SIZE", 2)
    def test_past_what_one_answer_holds_it_is_cut_and_names_its_rest(self):
        last = self._cursor(self.older_upload)
        first = self._cursor(self.aug)
        seen = []
        while first is not None:
            span = timeline_span(self._files(), first, last, UTC, self._tiles)
            self.assertLessEqual(len(span.photos), 2)
            seen += [photo.name for photo in span.photos]
            first = parse_cursor(span.rest) if span.rest else None

        self.assertEqual(
            seen,
            [
                "aug.jpg",
                "jul14-15.jpg",
                "jul14-12.jpg",
                "jul14-9.jpg",
                "jul02.jpg",
                "jun.jpg",
                "u-new.jpg",
                "u-old.jpg",
            ],
        )

    @patch("workspace.photos.services.timeline.SPAN_SIZE", 2)
    def test_a_cut_span_goes_on_past_a_photo_gone_while_it_was_read(self):
        # The first photo left out goes to the trash between the read of the
        # keys and the read of the rows: the photos after it are still owed.
        last = self._cursor(self.jul02)

        def tiles(rows):
            File.objects.filter(pk=self.jul14[1].pk).update(deleted_at=_at(2026, 12, 1))
            return self._tiles(rows)

        span = timeline_span(self._files(), self._cursor(self.aug), last, UTC, tiles)

        self.assertEqual(
            [photo.name for photo in span.photos], ["aug.jpg", "jul14-15.jpg"]
        )
        self.assertIsNotNone(span.rest)
        rest = timeline_span(
            self._files(), parse_cursor(span.rest), last, UTC, self._tiles
        )
        self.assertEqual(
            [photo.name for photo in rest.photos], ["jul14-9.jpg", "jul02.jpg"]
        )

    @patch("workspace.photos.services.timeline.SPAN_SIZE", 2)
    def test_a_span_of_exactly_one_answer_has_no_rest(self):
        span = self._span(self.aug, self.jul14[0])

        self.assertEqual(len(span.photos), 2)
        self.assertIsNone(span.rest)


class RecentSpanTests(TimelineTestCase):
    def setUp(self):
        super().setUp()
        self.photos = []
        for day in (3, 2, 1):
            photo = make_photo(self.user, f"up{day}.jpg", _at(2020, 1, 1, 12))
            File.objects.filter(pk=photo.pk).update(created_at=_at(2025, 3, day, 12))
            self.photos.append(File.objects.get(pk=photo.pk))

    def _cursor(self, photo):
        return parse_recent_cursor(encode_recent_cursor(photo))

    def test_the_photos_between_two_uploads_by_upload_day(self):
        span = recent_span(
            self._files(),
            self._cursor(self.photos[1]),
            self._cursor(self.photos[2]),
            UTC,
            self._tiles,
            follows=self._cursor(self.photos[0]),
        )

        self.assertEqual(
            _shape(span.entries),
            ["2025-03-02", "up2.jpg", "2025-03-01", "up1.jpg"],
        )
        self.assertEqual(
            [photo.cursor for photo in span.photos],
            [encode_recent_cursor(photo) for photo in span.photos],
        )

    @patch("workspace.photos.services.timeline.SPAN_SIZE", 1)
    def test_a_cut_span_names_its_rest_in_upload_order(self):
        span = recent_span(
            self._files(),
            self._cursor(self.photos[0]),
            self._cursor(self.photos[2]),
            UTC,
            self._tiles,
        )

        self.assertEqual([photo.name for photo in span.photos], ["up3.jpg"])
        self.assertEqual(span.rest, encode_recent_cursor(self.photos[1]))

    @patch("workspace.photos.services.timeline.SPAN_SIZE", 1)
    def test_a_cut_span_goes_on_past_a_photo_gone_while_it_was_read(self):
        def tiles(rows):
            File.objects.filter(pk=self.photos[1].pk).update(
                deleted_at=_at(2026, 12, 1)
            )
            return self._tiles(rows)

        span = recent_span(
            self._files(),
            self._cursor(self.photos[0]),
            self._cursor(self.photos[2]),
            UTC,
            tiles,
        )

        self.assertEqual([photo.name for photo in span.photos], ["up3.jpg"])
        self.assertEqual(span.rest, encode_recent_cursor(self.photos[1]))


class ChangedBetweenReadsTests(TimelineTestCase):
    """A page reads its keys, then its rows by key: a photo can change in
    between. That page leaves it out and ends at the photo before it."""

    def setUp(self):
        super().setUp()
        for day in (14, 13, 12):
            make_photo(self.user, f"jul{day}.jpg", _at(2024, 7, day, 12))
        self.jul13 = File.objects.get(name="jul13.jpg")

    def _page_while(self, change):
        def tiles(files):
            change()
            return self._tiles(files)

        return timeline_page(self._files(), START, UTC, tiles, page_size=2)

    def _names(self, page):
        return [f.name for f in page.photos]

    def test_a_photo_that_lost_its_date_shows_in_the_undated_bucket(self):
        # A rename to a name without a date takes back the date it gave.
        page = self._page_while(
            lambda: MediaItem.objects.filter(file=self.jul13).update(taken_at=None)
        )
        rest = self._page(parse_cursor(page.next_cursor), page_size=2)

        self.assertEqual(self._names(page), ["jul14.jpg"])
        self.assertEqual(self._names(rest), ["jul12.jpg", "jul13.jpg"])

    def test_a_photo_that_stopped_being_one_is_left_out(self):
        page = self._page_while(
            lambda: MediaItem.objects.filter(file=self.jul13).delete()
        )
        rest = self._page(parse_cursor(page.next_cursor), page_size=2)

        self.assertEqual(self._names(page), ["jul14.jpg"])
        self.assertEqual(self._names(rest), ["jul12.jpg"])

    def test_a_photo_out_of_the_scope_is_left_out(self):
        page = self._page_while(
            lambda: File.objects.filter(pk=self.jul13.pk).update(
                deleted_at=_at(2026, 12, 1)
            )
        )

        self.assertEqual(self._names(page), ["jul14.jpg"])


def _sorts(run):
    """How many of the queries *run* makes have SQLite sort what they read
    into a temporary b-tree for their ORDER BY."""
    return sum(
        any("TEMP B-TREE" in step and "ORDER BY" in step for step in plan)
        for _sql, plan in plans(run)
    )


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class LibrarySortTests(TimelineTestCase):
    """A page sorts its scope once, rest of its last day included.

    A scope not read from an index (``CaptureOrderTests``) is filtered on
    the files and ordered on their dates: nothing serves both, so each sort
    reads every photo in scope.
    """

    def setUp(self):
        super().setUp()
        for hour in (9, 12, 15):
            self._uploaded_when_taken(f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
        self.jul13 = self._uploaded_when_taken("jul13.jpg", _at(2024, 7, 13, 12))

    def _uploaded_when_taken(self, name, taken_at):
        f = make_photo(self.user, name, taken_at)
        File.objects.filter(pk=f.pk).update(created_at=taken_at)
        return f

    def _sorted_once(self, paginate):
        pages = []
        self.assertEqual(_sorts(lambda: pages.append(paginate())), 1)
        # Two photos asked for, the third of their day read on.
        self.assertEqual(len(pages[0].photos), 3)

    def test_the_timeline(self):
        self._sorted_once(lambda: self._page(page_size=2))

    def test_the_pages_above_a_date(self):
        position = parse_cursor(encode_cursor(self.jul13))
        self._sorted_once(
            lambda: newer_page(self._files(), position, UTC, self._tiles, page_size=2)
        )

    def test_recently_added(self):
        self._sorted_once(
            lambda: recent_page(self._files(), START, UTC, self._tiles, page_size=2)
        )


@skipUnless(connection.vendor == "sqlite", "SQLite query plans")
class CaptureOrderTests(TimelineTestCase):
    """A whole library is read in capture order from the index of its
    MediaItem rows (``in_capture_order``): a page sorts nothing, where the
    same pages of ``LibrarySortTests`` sort their scope."""

    JUL14 = ["jul14-15.jpg", "jul14-12.jpg", "jul14-9.jpg"]

    def setUp(self):
        super().setUp()
        for hour in (9, 12, 15):
            make_photo(self.user, f"jul14-{hour}.jpg", _at(2024, 7, 14, hour))
        self.jul13 = make_photo(self.user, "jul13.jpg", _at(2024, 7, 13, 12))
        make_photo(self.user, "jul12.jpg", _at(2024, 7, 12, 12))

    def _files(self):
        return in_capture_order(self.user, MINE, library_files(self.user))

    def _unsorted(self, paginate, names):
        pages = []
        self.assertEqual(_sorts(lambda: pages.append(paginate())), 0)
        self.assertEqual([photo.name for photo in pages[0].photos], names)

    def test_the_timeline(self):
        self._unsorted(lambda: self._page(page_size=2), self.JUL14)

    def test_the_page_after_a_cursor(self):
        position = parse_cursor(self._page(page_size=2).next_cursor)

        self._unsorted(
            lambda: self._page(position, page_size=2), ["jul13.jpg", "jul12.jpg"]
        )

    def test_the_pages_above_a_date(self):
        position = parse_cursor(encode_cursor(self.jul13))

        self._unsorted(
            lambda: newer_page(self._files(), position, UTC, self._tiles, page_size=2),
            self.JUL14,
        )

    def test_a_page_keeps_to_the_index_at_every_estimate(self):
        # SQLite before 3.47 leaves the ORDER BY out of its plan at one row
        # estimate, and reads the index whole to sort it. Each condition a
        # view adds moves the estimate a notch: eight of them walk it across
        # that value, for the page below a cursor and for the one above.
        below = parse_cursor(self._page(page_size=2).next_cursor)
        above = parse_cursor(encode_cursor(self.jul13))

        def read(listed, pages):
            pages.append(timeline_page(listed, below, UTC, self._tiles, page_size=2))
            pages.append(newer_page(listed, above, UTC, self._tiles, page_size=2))

        files = library_files(self.user)
        for notch in range(8):
            listed = in_capture_order(self.user, MINE, files)
            pages = []

            sorts = _sorts(partial(read, listed, pages))

            self.assertEqual(sorts, 0, f"{notch} more conditions")
            self.assertEqual(
                [[photo.name for photo in page.photos] for page in pages],
                [["jul13.jpg", "jul12.jpg"], self.JUL14],
            )
            files = files.exclude(media_item__width=notch)

    def test_a_group_s_library(self):
        family = Group.objects.create(name="Family")
        self.user.groups.add(family)
        root = tree.create_folder(owner=self.user, name="Family", group=family)
        for day in (1, 2, 3):
            make_photo(self.user, f"aug{day}.jpg", _at(2024, 8, day, 12), parent=root)
        files = in_capture_order(self.user, family, library_files(self.user, family))

        self._unsorted(
            lambda: timeline_page(files, START, UTC, self._tiles, page_size=2),
            ["aug3.jpg", "aug2.jpg"],
        )

    def test_a_span_reads_the_index_between_its_two_ends(self):
        # Bounded at one end only, the index is read from there to the end
        # of the library: every span would cost the photos above or below
        # it. Between its ends, SQLite reads the stretch backward, in order,
        # or forward and then sorts it: which one changes with its version
        # and with how many conditions the view adds, and costs the span
        # either way.
        first = parse_cursor(encode_cursor(File.objects.get(name="jul14-12.jpg")))
        last = parse_cursor(encode_cursor(self.jul13))
        spans = []

        ran = plans(
            lambda: spans.append(
                timeline_span(self._files(), first, last, UTC, self._tiles)
            )
        )

        self.assertEqual(
            [photo.name for photo in spans[0].photos],
            ["jul14-12.jpg", "jul14-9.jpg", "jul13.jpg"],
        )
        reads = [
            (sql, step)
            for sql, plan in ran
            for step in plan
            if "media_item_personal_idx" in step
        ]
        self.assertTrue(reads)
        for sql, step in reads:
            self.assertIn("taken_at>? AND taken_at<?", step)
            # The lower bound is the span's end: "is dated" is one too, the
            # oldest photo there is, and the plan would read the same.
            self.assertNotIn('"taken_at" IS NOT NULL', sql)

    def test_a_span_into_the_undated_bucket_stops_before_the_undated_photos(self):
        undated = self._undated("scan.jpg", _at(2025, 1, 1))
        first = parse_cursor(encode_cursor(self.jul13))
        last = parse_cursor(
            encode_cursor(File.objects.select_related("media_item").get(pk=undated.pk))
        )
        spans = []

        ran = plans(
            lambda: spans.append(
                timeline_span(self._files(), first, last, UTC, self._tiles)
            )
        )

        self.assertEqual(
            [photo.name for photo in spans[0].photos],
            ["jul13.jpg", "jul12.jpg", "scan.jpg"],
        )
        dated = [
            step
            for _sql, plan in ran
            for step in plan
            if "media_item_personal_idx" in step and "taken_at=?" not in step
        ]
        self.assertTrue(dated)
        for step in dated:
            self.assertIn("taken_at>? AND taken_at<?", step)

    def test_a_cursor_bounds_what_the_index_reads(self):
        # Unbounded, the index is read from the newest photo down to the
        # cursor: every page costs the photos above it.
        position = parse_cursor(self._page(page_size=2).next_cursor)

        reads = [
            step
            for _sql, plan in plans(lambda: self._page(position, page_size=2))
            for step in plan
            # taken_at=? is how SQLite writes IS NULL: the Undated bucket,
            # which no cursor on a date reaches into.
            if "media_item_personal_idx" in step and "taken_at=?" not in step
        ]

        self.assertTrue(reads)
        for step in reads:
            self.assertIn("taken_at<?", step)


class LibraryCountsTests(TimelineTestCase):
    def test_years_newest_first_then_undated(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2024, 1, 1, 12))
        make_photo(self.user, "c.jpg", _at(2022, 1, 1, 12))
        self._undated("d.jpg", _at(2025, 1, 1))

        self.assertEqual(
            library_counts(library_files(self.user), UTC).years(),
            [(2024, 2), (2022, 1), (None, 1)],
        )

    def test_years_are_local(self):
        # 23:30 UTC on New Year's Eve is already next year in Paris.
        make_photo(self.user, "a.jpg", _at(2023, 12, 31, 23, 30))

        self.assertEqual(
            library_counts(library_files(self.user), PARIS).years(), [(2024, 1)]
        )

    def test_years_are_local_west_of_utc(self):
        # 05:00 UTC on New Year's Day is still the eve in Los Angeles.
        make_photo(self.user, "a.jpg", _at(2024, 1, 1, 5))

        self.assertEqual(
            library_counts(library_files(self.user), LOS_ANGELES).years(), [(2023, 1)]
        )

    def test_a_year_starts_at_local_midnight(self):
        # New Year's Day falls in the southern summer: Auckland is UTC+13.
        midnight = datetime(2024, 1, 1, tzinfo=AUCKLAND)
        make_photo(self.user, "first.jpg", midnight)
        make_photo(self.user, "last.jpg", midnight - timedelta(microseconds=1))
        make_photo(
            self.user, "late.jpg", datetime(2024, 12, 31, 23, 59, tzinfo=AUCKLAND)
        )

        self.assertEqual(
            library_counts(library_files(self.user), AUCKLAND).years(),
            [(2024, 2), (2023, 1)],
        )

    def test_years_spread_across_decades(self):
        for year in (1999, 2003, 2024):
            make_photo(self.user, f"{year}.jpg", _at(year, 6, 1))

        self.assertEqual(
            library_counts(library_files(self.user), PARIS).years(),
            [(2024, 1), (2003, 1), (1999, 1)],
        )

    def test_a_library_without_dates(self):
        self._undated("a.jpg", _at(2025, 1, 1))

        self.assertEqual(
            library_counts(library_files(self.user), PARIS).years(), [(None, 1)]
        )

    def test_an_empty_library(self):
        counts = library_counts(library_files(self.user), PARIS)

        self.assertEqual(counts.years(), [])
        self.assertEqual(counts.types(), {"photos": 0, "videos": 0})

    def test_photos_and_videos_are_counted_apart_and_by_year(self):
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))
        make_photo(self.user, "b.jpg", _at(2022, 7, 14, 12))
        self._undated("c.jpg", _at(2025, 1, 1))
        make_video(self.user, "clip.webm", _at(2024, 7, 20, 12))

        counts = library_counts(library_files(self.user), UTC)

        self.assertEqual(counts.types(), {"photos": 3, "videos": 1})
        self.assertEqual(counts.years(), [(2024, 2), (2022, 1), (None, 1)])
        self.assertEqual(
            counts.years(MediaItem.MediaType.PHOTO), [(2024, 1), (2022, 1), (None, 1)]
        )
        self.assertEqual(counts.years(MediaItem.MediaType.VIDEO), [(2024, 1)])

    def test_dates_far_from_now_are_counted_too(self):
        make_photo(self.user, "print.jpg", _at(1850, 6, 1, 12))
        # A camera clock left at its last day: already the next one in Tokyo.
        make_photo(self.user, "clock.jpg", _at(9999, 12, 31, 23, 30))
        make_photo(self.user, "a.jpg", _at(2024, 7, 14, 12))

        for zone in (UTC, PARIS, TOKYO, LOS_ANGELES):
            with self.subTest(zone=zone):
                self.assertEqual(
                    library_counts(library_files(self.user), zone).years(),
                    [(9999, 1), (2024, 1), (1850, 1)],
                )

    def test_dates_far_from_now_are_read_with_the_others(self):
        # In the same query: a date moved meanwhile is counted once, in one year.
        for name in ("a.jpg", "b.jpg"):
            make_photo(self.user, name, _at(1850, 6, 1, 12))
        make_video(self.user, "clip.webm", _at(1850, 6, 1, 12))
        make_photo(self.user, "c.jpg", _at(2024, 7, 14, 12))
        files = library_files(self.user)

        with self.assertNumQueries(1):
            counts = library_counts(files, PARIS)

        self.assertEqual(counts.types(), {"photos": 3, "videos": 1})
        self.assertEqual(
            counts.years(MediaItem.MediaType.PHOTO), [(2024, 1), (1850, 2)]
        )
        self.assertEqual(counts.years(MediaItem.MediaType.VIDEO), [(1850, 1)])

    def test_the_years_compared_in_sql_meet_those_dated_in_python(self):
        # From the start of next year back YEARS_COMPARED years, as of now.
        newest, oldest = 2027, 2027 - YEARS_COMPARED + 1
        for name, taken_at in (
            ("after.jpg", datetime(newest + 1, 1, 1, tzinfo=PARIS)),
            ("newest.jpg", datetime(newest + 1, 1, 1, tzinfo=PARIS) - _TICK),
            ("oldest.jpg", datetime(oldest, 1, 1, tzinfo=PARIS)),
            ("before.jpg", datetime(oldest, 1, 1, tzinfo=PARIS) - _TICK),
        ):
            make_photo(self.user, name, taken_at.astimezone(UTC))

        with patch("django.utils.timezone.now", return_value=_at(2026, 6, 1)):
            counts = library_counts(library_files(self.user), PARIS)

        self.assertEqual(
            counts.years(),
            [(newest + 1, 1), (newest, 1), (oldest, 1), (oldest - 1, 1)],
        )

    def test_a_photo_before_the_first_day_counts_in_its_year(self):
        # Still the year 0 in New York.
        make_photo(self.user, "first.jpg", _at(1, 1, 1, 2))
        make_photo(self.user, "second.jpg", _at(1, 1, 2, 12))

        self.assertEqual(
            library_counts(library_files(self.user), NEW_YORK).years(), [(1, 2)]
        )


class CursorTests(SimpleTestCase):
    def test_round_trip(self):
        class _MediaItem:
            taken_at = _at(2024, 7, 14, 12, 30, 1, 123456)

        class _File:
            media_item = _MediaItem()
            uuid = uuid4()
            created_at = _at(2025, 1, 1)

        position = parse_cursor(encode_cursor(_File()))

        self.assertEqual(
            position,
            Position(undated=False, before=_MediaItem.taken_at, after_uuid=_File.uuid),
        )

    def test_undated_cursor_uses_the_upload_date(self):
        class _MediaItem:
            taken_at = None

        class _File:
            media_item = _MediaItem()
            uuid = uuid4()
            created_at = _at(2025, 1, 1, 8)

        position = parse_cursor(encode_cursor(_File()))

        self.assertTrue(position.undated)
        self.assertEqual(position.before, _File.created_at)

    def test_malformed(self):
        for raw in (
            "",
            "garbage",
            "x123.00000000-0000-0000-0000-000000000000",
            "d123.not-a-uuid-at-all-but-36-chars-long",
            "d99999999999999999999.00000000-0000-0000-0000-000000000000",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_cursor(raw)


class ParseDatePositionTests(SimpleTestCase):
    def test_bounds(self):
        cases = {
            "2024-07-14": date(2024, 7, 15),
            "2024-02-29": date(2024, 3, 1),
            "2024-07": date(2024, 8, 1),
            "2024-12": date(2025, 1, 1),
            "2024": date(2025, 1, 1),
        }
        for raw, end in cases.items():
            with self.subTest(raw=raw):
                position = parse_date_position(raw, PARIS)
                self.assertEqual(
                    position.before,
                    datetime(end.year, end.month, end.day, tzinfo=PARIS),
                )
                self.assertFalse(position.undated)
                self.assertFalse(position.continues_page)

    def test_undated(self):
        self.assertEqual(parse_date_position("undated", UTC), Position(undated=True))

    def test_a_period_ending_with_the_calendar_has_no_bound(self):
        for raw in ("9999", "9999-12", "9999-12-31"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_date_position(raw, TOKYO), START)

    def test_the_periods_before_the_last_day_keep_theirs(self):
        self.assertEqual(
            parse_date_position("9999-11", TOKYO).before,
            datetime(9999, 12, 1, tzinfo=TOKYO),
        )
        self.assertEqual(
            parse_date_position("9999-12-30", TOKYO).before,
            datetime(9999, 12, 31, tzinfo=TOKYO),
        )

    def test_malformed(self):
        for raw in (
            "",
            "yesterday",
            "2024-13",
            "2023-02-29",
            "24-07-14",
            "0000",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_date_position(raw, UTC)

    def test_day_bound_is_midnight_after_the_day(self):
        position = parse_date_position("2024-07-14", UTC)

        self.assertEqual(position.before - timedelta(days=1), _at(2024, 7, 14))


class TileActionTests(TimelineTestCase):
    def test_the_registry_decides_who_may_star_a_photo(self):
        mine = make_photo(self.user, "mine.jpg", _at(2024, 7, 14, 12))
        stranger = User.objects.create_user(username="stranger", password="p")
        theirs = make_photo(stranger, "theirs.jpg", _at(2024, 7, 14, 12))

        mark_tile_actions([mine, theirs], self.user)

        self.assertTrue(mine.can_favorite)
        self.assertFalse(theirs.can_favorite)

    def test_permissions_are_read_once_for_the_page(self):
        bob = User.objects.create_user(username="bob", password="p")
        shared = []
        for i in range(5):
            f = make_photo(bob, f"s{i}.jpg", _at(2024, 7, 14, 12))
            FileShare.objects.create(
                file=f,
                shared_by=bob,
                shared_with=self.user,
                permission=FileShare.Permission.READ_ONLY,
            )
            shared.append(f)

        with CaptureQueriesContext(connection) as one:
            mark_tile_actions(shared[:1], self.user)
        with CaptureQueriesContext(connection) as five:
            mark_tile_actions(shared, self.user)

        self.assertEqual(len(five), len(one))
        self.assertTrue(all(f.can_favorite for f in shared))
        # Read only: what everyone sees of them is not theirs to correct.
        self.assertFalse(any(f.can_edit_details for f in shared))

    def test_only_who_may_edit_a_photo_may_correct_its_date_and_place(self):
        mine = make_photo(self.user, "mine.jpg", _at(2024, 7, 14, 12))
        stranger = User.objects.create_user(username="stranger", password="p")
        theirs = make_photo(stranger, "theirs.jpg", _at(2024, 7, 14, 12))

        mark_tile_actions([mine, theirs], self.user)

        self.assertTrue(mine.can_edit_details)
        self.assertFalse(theirs.can_edit_details)
