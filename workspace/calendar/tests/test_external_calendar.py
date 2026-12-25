from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from rest_framework import status as http_status
from rest_framework.test import APITestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.models_external import ExternalCalendar
from workspace.calendar.recurrence import occurrences_in_range
from workspace.calendar.services import ics_sync
from workspace.calendar.services.ics_sync import sync_external_calendar
from workspace.calendar.tasks import sync_external_calendar_task
from workspace.common.task_priority import INTERACTIVE_PRIORITY
from workspace.common.tests.network import FakeNetwork, http_response
from workspace.common.tests.parameter_limit import sqlite_parameter_limit
from workspace.common.url_guard import UnsafeUrl
from workspace.users.services.settings import set_setting

User = get_user_model()

# ─── ICS fixtures ───────────────────────────────────────────

ICS_FEED = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-event-1@example.com\r\n"
    "DTSTART:20260401T100000Z\r\n"
    "DTEND:20260401T110000Z\r\n"
    "SUMMARY:External Meeting\r\n"
    "DESCRIPTION:A synced event\r\n"
    "LOCATION:Remote\r\n"
    "SEQUENCE:0\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-event-2@example.com\r\n"
    "DTSTART:20260402T140000Z\r\n"
    "DTEND:20260402T150000Z\r\n"
    "SUMMARY:External Standup\r\n"
    "SEQUENCE:1\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_FEED_UPDATED = ICS_FEED.replace(
    "SUMMARY:External Meeting", "SUMMARY:External Meeting (v2)"
).replace("SEQUENCE:0", "SEQUENCE:1")

ICS_FEED_REMOVED = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-event-2@example.com\r\n"
    "DTSTART:20260402T140000Z\r\n"
    "DTEND:20260402T150000Z\r\n"
    "SUMMARY:External Standup\r\n"
    "SEQUENCE:1\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_ALL_DAY = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-allday@example.com\r\n"
    "DTSTART;VALUE=DATE:20260501\r\n"
    "DTEND;VALUE=DATE:20260502\r\n"
    "SUMMARY:Holiday\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_RECURRING = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-recurring@example.com\r\n"
    "DTSTART:20260401T090000Z\r\n"
    "DTEND:20260401T100000Z\r\n"
    "SUMMARY:Daily Sync\r\n"
    "RRULE:FREQ=DAILY;INTERVAL=1;COUNT=10\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_RECURRING_SIMPLE = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-recurring-simple@example.com\r\n"
    "DTSTART:20260401T090000Z\r\n"
    "DTEND:20260401T100000Z\r\n"
    "SUMMARY:Weekly Sync\r\n"
    "RRULE:FREQ=WEEKLY\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_WITH_ORGANIZER = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-organized@example.com\r\n"
    "DTSTART:20260601T100000Z\r\n"
    "DTEND:20260601T110000Z\r\n"
    "SUMMARY:Organized Meeting\r\n"
    "ORGANIZER;CN=External Boss:mailto:boss@external.com\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

ICS_NO_ORGANIZER = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//Test//Test//EN\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-anonymous@example.com\r\n"
    "DTSTART:20260602T100000Z\r\n"
    "DTEND:20260602T110000Z\r\n"
    "SUMMARY:Anonymous Meeting\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


ICS_WITH_EXDATE = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:ext-exdate@example.com\r\n"
    "DTSTART:20260401T090000Z\r\n"
    "DTEND:20260401T100000Z\r\n"
    "RRULE:FREQ=DAILY;COUNT=5\r\n"
    "EXDATE:20260403T090000Z\r\n"
    "SUMMARY:Standup\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def _feed_of(uids):
    events = "".join(
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTART:20260401T100000Z\r\n"
        "DTEND:20260401T110000Z\r\n"
        "SUMMARY:Bulk\r\n"
        "END:VEVENT\r\n"
        for uid in uids
    )
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{events}END:VCALENDAR\r\n"


def _mock_response(text, status_code=200, etag=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.iter_bytes.return_value = [text.encode()]
    resp.encoding = "utf-8"
    resp.headers = {"ETag": etag} if etag else {}
    resp.raise_for_status = MagicMock()
    return resp


def _serve(client, response):
    """Make the mocked client's next streamed request answer *response*."""
    client.stream.return_value.__enter__.return_value = response


def _mock_httpx(mock_httpx, response):
    """Configure mock_httpx.Client to stream the given response."""
    mock_client = MagicMock()
    mock_client.__enter__ = lambda s: s
    mock_client.__exit__ = MagicMock(return_value=False)
    _serve(mock_client, response)
    mock_httpx.Client.return_value = mock_client
    return mock_client


# ─── Model Tests ────────────────────────────────────────────


class ExternalCalendarModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@test.com",
            password="pass123",
        )
        self.calendar = Calendar.objects.create(name="Google", owner=self.user)

    def test_create_external_calendar(self):
        ext = ExternalCalendar.objects.create(
            calendar=self.calendar,
            url="https://calendar.google.com/calendar/ical/test/basic.ics",
        )
        self.assertIsNotNone(ext.uuid)
        self.assertEqual(ext.calendar, self.calendar)
        self.assertTrue(ext.is_active)
        self.assertIsNone(ext.last_synced_at)

    def test_onetoone_relationship(self):
        ExternalCalendar.objects.create(
            calendar=self.calendar,
            url="https://example.com/feed.ics",
        )
        self.calendar.refresh_from_db()
        self.assertIsNotNone(self.calendar.external_source)

    def test_str_representation(self):
        ext = ExternalCalendar.objects.create(
            calendar=self.calendar,
            url="https://example.com/feed.ics",
        )
        self.assertIn("Google", str(ext))


# ─── Sync Service Tests ────────────────────────────────────


class SyncExternalCalendarTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="sync_user",
            email="sync@test.com",
            password="pass123",
        )
        self.calendar = Calendar.objects.create(name="External Feed", owner=self.user)
        self.ext = ExternalCalendar.objects.create(
            calendar=self.calendar,
            url="https://example.com/feed.ics",
        )

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_creates_events(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response(ICS_FEED, etag='"v1"'))

        sync_external_calendar(self.ext)

        events = Event.objects.filter(calendar=self.calendar).order_by("start")
        self.assertEqual(events.count(), 2)
        self.assertEqual(events[0].title, "External Meeting")
        self.assertEqual(events[0].ical_uid, "ext-event-1@example.com")
        self.assertEqual(events[1].title, "External Standup")

        self.ext.refresh_from_db()
        self.assertIsNotNone(self.ext.last_synced_at)
        self.assertEqual(self.ext.last_etag, '"v1"')
        self.assertEqual(self.ext.last_error, "")

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_the_feed_is_fetched_and_read_outside_any_transaction(self, mock_httpx):
        """A slow feed, or a long one, must not hold the database's write lock:
        on SQLite a transaction takes it from its first statement, for every
        writer."""
        _mock_httpx(mock_httpx, _mock_response(ICS_FEED))
        baseline = len(connection.atomic_blocks)
        depths = []

        def noting(step):
            def run(*args):
                depths.append(len(connection.atomic_blocks))
                return step(*args)

            return run

        with (
            patch.object(ics_sync, "_fetch_feed", noting(ics_sync._fetch_feed)),
            patch.object(ics_sync, "read_calendar", noting(ics_sync.read_calendar)),
        ):
            sync_external_calendar(self.ext)

        self.assertEqual(depths, [baseline, baseline])
        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 2)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_updates_existing_events(self, mock_httpx):
        client = _mock_httpx(mock_httpx, _mock_response(ICS_FEED))
        sync_external_calendar(self.ext)

        # Second sync with updated title
        _serve(client, _mock_response(ICS_FEED_UPDATED))
        self.ext.last_etag = ""
        self.ext.save()
        sync_external_calendar(self.ext)

        event = Event.objects.get(
            ical_uid="ext-event-1@example.com", calendar=self.calendar
        )
        self.assertEqual(event.title, "External Meeting (v2)")
        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 2)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_removes_deleted_events(self, mock_httpx):
        client = _mock_httpx(mock_httpx, _mock_response(ICS_FEED))
        sync_external_calendar(self.ext)
        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 2)

        _serve(client, _mock_response(ICS_FEED_REMOVED))
        self.ext.last_etag = ""
        self.ext.save()
        sync_external_calendar(self.ext)

        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 1)
        self.assertTrue(
            Event.objects.filter(ical_uid="ext-event-2@example.com").exists()
        )
        self.assertFalse(
            Event.objects.filter(ical_uid="ext-event-1@example.com").exists()
        )

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_skips_on_304(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response("", status_code=304))

        self.ext.last_etag = '"v1"'
        self.ext.save()
        sync_external_calendar(self.ext)

        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 0)
        self.ext.refresh_from_db()
        self.assertIsNotNone(self.ext.last_synced_at)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_all_day_event(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response(ICS_ALL_DAY))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-allday@example.com")
        self.assertTrue(event.all_day)
        self.assertEqual(event.title, "Holiday")

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_recurring_event(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response(ICS_RECURRING))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-recurring@example.com")
        self.assertTrue(event.is_recurring)
        self.assertIn("FREQ=DAILY", event.recurrence_rule)
        self.assertIn("COUNT=10", event.recurrence_rule)
        # COUNT=10 daily from April 1 → last occurrence ends April 10
        self.assertIsNotNone(event.recurrence_until)
        self.assertEqual(event.recurrence_until.day, 10)
        self.assertEqual(event.recurrence_until.month, 4)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_keeps_excluded_dates(self, mock_httpx):
        """An EXDATE the feed sent must survive the import.

        Dropping it silently resurrects an occurrence the organiser cancelled,
        which is wrong data rather than merely unfaithful text.
        """
        _mock_httpx(mock_httpx, _mock_response(ICS_WITH_EXDATE))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-exdate@example.com")
        self.assertIn("EXDATE", event.recurrence_rule)
        days = [
            occ.day
            for occ in occurrences_in_range(
                event,
                datetime(2026, 4, 1, tzinfo=UTC),
                datetime(2026, 4, 10, tzinfo=UTC),
            )
        ]
        # COUNT bounds the RRULE's own set (Apr 1-5) and EXDATE removes from
        # it; the excluded day is not made up at the end.
        self.assertEqual(days, [1, 2, 4, 5])

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_unbounded_recurring_event(self, mock_httpx):
        # No COUNT or UNTIL on the RRULE: the series is recurring but has no
        # derivable bound.
        _mock_httpx(mock_httpx, _mock_response(ICS_RECURRING_SIMPLE))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-recurring-simple@example.com")
        self.assertTrue(event.is_recurring)
        self.assertIn("FREQ=WEEKLY", event.recurrence_rule)
        self.assertIsNone(event.recurrence_until)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_parses_organizer_email(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response(ICS_WITH_ORGANIZER))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-organized@example.com")
        self.assertEqual(event.external_organizer, "boss@external.com")

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_without_organizer_defaults_to_empty(self, mock_httpx):
        _mock_httpx(mock_httpx, _mock_response(ICS_NO_ORGANIZER))

        sync_external_calendar(self.ext)

        event = Event.objects.get(ical_uid="ext-anonymous@example.com")
        self.assertEqual(event.external_organizer, "")

    def test_unique_constraint_on_calendar_ical_uid(self):
        # The partial UniqueConstraint on (calendar, ical_uid) closes
        # the duplicate-creation race at the DB layer regardless of any
        # worker race. Without it, two concurrent ICS syncs could each
        # walk the same VEVENT and both INSERT a row.
        from django.db import IntegrityError, transaction
        from django.utils import timezone

        Event.objects.create(
            calendar=self.calendar,
            ical_uid="ext-event-1@example.com",
            owner=self.user,
            title="First",
            start=timezone.now(),
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Event.objects.create(
                calendar=self.calendar,
                ical_uid="ext-event-1@example.com",
                owner=self.user,
                title="Duplicate",
                start=timezone.now(),
            )

    def test_unique_constraint_allows_multiple_null_ical_uid(self):
        # Native events have ical_uid=NULL; the partial constraint is
        # conditioned on a non-null, non-empty UID so creating many
        # native events on the same calendar still works.
        from django.utils import timezone

        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="Native 1",
            start=timezone.now(),
        )
        Event.objects.create(
            calendar=self.calendar,
            owner=self.user,
            title="Native 2",
            start=timezone.now(),
        )
        self.assertEqual(
            Event.objects.filter(calendar=self.calendar, ical_uid__isnull=True).count(),
            2,
        )

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_recovers_from_concurrent_creation_via_update_or_create(
        self, mock_httpx
    ):
        # Simulate the race: a competing worker has already created an
        # Event for the same (calendar, ical_uid) before our sync's
        # update_or_create runs. The constraint would make a plain
        # ``create()`` raise IntegrityError, but ``update_or_create``
        # catches that and falls back to an UPDATE - so the second sync
        # converges to the latest defaults without raising and without
        # creating a duplicate row.
        from django.utils import timezone

        # Pre-create the row that the feed would otherwise insert.
        Event.objects.create(
            calendar=self.calendar,
            ical_uid="ext-event-1@example.com",
            owner=self.user,
            title="Stale Title",
            start=timezone.now(),
        )

        _mock_httpx(mock_httpx, _mock_response(ICS_FEED))
        sync_external_calendar(self.ext)  # must not raise

        events = Event.objects.filter(
            calendar=self.calendar,
            ical_uid="ext-event-1@example.com",
        )
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.first().title, "External Meeting")

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_skips_db_writes_when_event_unchanged(self, mock_httpx):
        # Feeds that don't emit ETag/Last-Modified return 200 on every
        # poll. Without the skip-if-unchanged guard, ``update_or_create``
        # would rewrite every row on every 15-min sync - ``updated_at``
        # would constantly advance even though nothing actually changed
        # upstream. Pinning this here so a regression brings the
        # "calendars seem to update permanently" report back.
        client = _mock_httpx(mock_httpx, _mock_response(ICS_FEED))
        sync_external_calendar(self.ext)

        before = {
            e.ical_uid: e.updated_at
            for e in Event.objects.filter(calendar=self.calendar)
        }
        self.assertEqual(len(before), 2)

        # Same feed body, no ETag → server returns 200 again.
        _serve(client, _mock_response(ICS_FEED))
        self.ext.refresh_from_db()
        sync_external_calendar(self.ext, force=True)

        after = {
            e.ical_uid: e.updated_at
            for e in Event.objects.filter(calendar=self.calendar)
        }
        self.assertEqual(before, after)

    @patch("workspace.calendar.services.ics_sync.httpx2")
    def test_sync_of_a_feed_past_the_parameter_limit_removes_what_left_it(
        self, mock_httpx
    ):
        parameter_limit = 40
        uids = [f"bulk-{i}@example.com" for i in range(parameter_limit * 2)]
        client = _mock_httpx(mock_httpx, _mock_response(_feed_of(uids)))
        sync_external_calendar(self.ext)

        _serve(client, _mock_response(_feed_of(uids[1:])))
        with sqlite_parameter_limit(parameter_limit):
            sync_external_calendar(self.ext)

        self.assertEqual(
            set(
                Event.objects.filter(calendar=self.calendar).values_list(
                    "ical_uid", flat=True
                )
            ),
            set(uids[1:]),
        )


def _generated_at(stamp, *events):
    """A feed that dates its events from the request, as Google's does."""
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            *(
                line
                for uid, *lines in events
                for line in (
                    "BEGIN:VEVENT",
                    f"UID:{uid}",
                    f"DTSTAMP:{stamp}",
                    f"LAST-MODIFIED:{stamp}",
                    *lines,
                    "END:VEVENT",
                )
            ),
            "END:VCALENDAR",
            "",
        ]
    )


@patch("workspace.calendar.services.ics_sync.httpx2")
class UnchangedFeedTests(TestCase):
    """A feed whose server knows no ETag comes back whole at every poll."""

    MEETING = ("meeting@example.com", "DTSTART:20260701T090000", "SUMMARY:Meeting")

    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="pass123")
        set_setting(self.user, "core", "timezone", "Europe/Paris")
        self.calendar = Calendar.objects.create(name="Feed", owner=self.user)
        self.ext = ExternalCalendar.objects.create(
            calendar=self.calendar, url="https://example.com/feed.ics"
        )

    def _poll(self, mock_httpx, text, etag="", **options):
        """Sync the feed serving *text*; return whether its events were read."""
        _mock_httpx(mock_httpx, _mock_response(text, etag=etag))
        self.ext.refresh_from_db()
        with patch.object(
            ics_sync, "read_calendar", wraps=ics_sync.read_calendar
        ) as read:
            sync_external_calendar(self.ext, **options)
        self.ext.refresh_from_db()
        return read.called

    def _start(self):
        return Event.objects.get(calendar=self.calendar).start

    def test_it_is_not_read_again(self, mock_httpx):
        first = _generated_at("20260601T080000Z", self.MEETING)
        self.assertTrue(self._poll(mock_httpx, first))
        ExternalCalendar.objects.update(last_synced_at=None, last_error="Timed out")

        again = _generated_at("20260601T081500Z", self.MEETING)
        self.assertFalse(self._poll(mock_httpx, again))

        self.assertIsNotNone(self.ext.last_synced_at)
        self.assertEqual(self.ext.last_error, "")

    def test_one_that_says_something_else_is(self, mock_httpx):
        self._poll(mock_httpx, _generated_at("20260601T080000Z", self.MEETING))

        moved = (self.MEETING[0], "DTSTART:20260701T100000", "SUMMARY:Meeting")
        self.assertTrue(
            self._poll(mock_httpx, _generated_at("20260601T080000Z", moved))
        )

        self.assertEqual(self._start(), datetime(2026, 7, 1, 8, tzinfo=UTC))

    def test_its_floating_times_follow_the_owner(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        self._poll(mock_httpx, feed)
        self.assertEqual(self._start(), datetime(2026, 7, 1, 7, tzinfo=UTC))

        set_setting(self.user, "core", "timezone", "Asia/Tokyo")
        self.assertTrue(self._poll(mock_httpx, feed))

        self.assertEqual(self._start(), datetime(2026, 7, 1, 0, tzinfo=UTC))

    def test_an_upgrade_reads_it_again(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        with override_settings(APP_VERSION="1.0.0"):
            self._poll(mock_httpx, feed)
            self.assertFalse(self._poll(mock_httpx, feed))

        with override_settings(APP_VERSION="1.1.0"):
            self.assertTrue(self._poll(mock_httpx, feed))

    def test_another_day_reads_it_again(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        now = datetime(2026, 6, 1, 21, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=now):
            self._poll(mock_httpx, feed)
            self.assertFalse(self._poll(mock_httpx, feed))
        Event.objects.filter(calendar=self.calendar).delete()

        with patch("django.utils.timezone.now", return_value=now + timedelta(hours=2)):
            self.assertTrue(self._poll(mock_httpx, feed))

        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 1)

    def test_one_that_fills_another_calendar_is_read_again(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        self._poll(mock_httpx, feed)

        self.calendar = Calendar.objects.create(name="Other", owner=self.user)
        ExternalCalendar.objects.update(calendar=self.calendar)
        self.ext = ExternalCalendar.objects.get()
        self.assertTrue(self._poll(mock_httpx, feed))

        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 1)

    def test_its_etag_does_not_replace_the_one_of_a_newer_feed(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        self._poll(mock_httpx, feed, etag='"1"')
        self.assertFalse(self._poll(mock_httpx, feed, etag='"1-again"'))
        self.assertEqual(self.ext.last_etag, '"1-again"')

        read = ics_sync._digest

        def another_run_stores_a_newer_feed(*args):
            ExternalCalendar.objects.update(last_etag='"2"', last_digest="newer")
            return read(*args)

        with patch.object(ics_sync, "_digest", another_run_stores_a_newer_feed):
            self._poll(mock_httpx, feed, etag='"1"')

        self.assertEqual(self.ext.last_etag, '"2"')

    def test_one_with_an_unreadable_event_is_read_at_every_poll(self, mock_httpx):
        broken = ("broken@example.com", "DTSTART:tomorrow", "SUMMARY:Broken")
        feed = _generated_at("20260601T080000Z", self.MEETING, broken)

        self.assertTrue(self._poll(mock_httpx, feed))
        self.assertTrue(self._poll(mock_httpx, feed))

    def test_syncing_by_hand_restores_what_the_feed_holds(self, mock_httpx):
        feed = _generated_at("20260601T080000Z", self.MEETING)
        self._poll(mock_httpx, feed)
        Event.objects.filter(calendar=self.calendar).delete()

        sync_external_calendar_task(str(self.ext.uuid))

        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 1)

    def test_a_304_forgets_the_error_of_the_poll_before(self, mock_httpx):
        ExternalCalendar.objects.update(last_etag='"v1"', last_error="Timed out")
        self.ext.refresh_from_db()
        _mock_httpx(mock_httpx, _mock_response("", status_code=304))

        sync_external_calendar(self.ext)

        self.ext.refresh_from_db()
        self.assertEqual(self.ext.last_error, "")


# ─── Celery Task Tests ─────────────────────────────────────


class SyncTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="task_user",
            email="task@test.com",
            password="pass123",
        )
        self.calendar = Calendar.objects.create(name="Task Cal", owner=self.user)
        self.ext = ExternalCalendar.objects.create(
            calendar=self.calendar,
            url="https://example.com/feed.ics",
        )

    @patch("workspace.calendar.services.ics_sync.sync_external_calendar")
    def test_sync_single_task(self, mock_sync):
        from workspace.calendar.tasks import sync_external_calendar_task

        sync_external_calendar_task(str(self.ext.uuid))
        mock_sync.assert_called_once()
        self.assertEqual(mock_sync.call_args[0][0].uuid, self.ext.uuid)

    @patch("workspace.calendar.tasks.sync_external_calendar_task")
    def test_sync_all_dispatches_active(self, mock_task):
        mock_task.delay = MagicMock()
        cal2 = Calendar.objects.create(name="Inactive", owner=self.user)
        ExternalCalendar.objects.create(
            calendar=cal2,
            url="https://example.com/inactive.ics",
            is_active=False,
        )

        from workspace.calendar.tasks import sync_all_external_calendars

        sync_all_external_calendars()

        # Only the active one should be dispatched. The dispatcher passes a
        # claim_token as second arg so the worker can CAS-pin its update.
        mock_task.delay.assert_called_once()
        self.assertEqual(mock_task.delay.call_args.args[0], str(self.ext.uuid))

    @patch("workspace.calendar.services.ics_sync.sync_external_calendar")
    def test_sync_task_records_error(self, mock_sync):
        mock_sync.side_effect = Exception("Network error")
        from workspace.calendar.tasks import sync_external_calendar_task

        with self.assertRaises(Exception):
            sync_external_calendar_task(str(self.ext.uuid))

        self.ext.refresh_from_db()
        self.assertEqual(self.ext.last_error, "Unexpected error, see the server logs.")

    @patch("workspace.calendar.tasks.sync_external_calendar_task")
    def test_dispatcher_does_not_double_enqueue_on_back_to_back_runs(self, mock_task):
        # Two dispatcher passes against the same due row must enqueue at
        # most once. The first pass atomically advances last_synced_at out
        # of the due window so the second pass can no longer match.
        mock_task.delay = MagicMock()

        from workspace.calendar.tasks import sync_all_external_calendars

        sync_all_external_calendars()
        sync_all_external_calendars()

        mock_task.delay.assert_called_once()
        self.assertEqual(mock_task.delay.call_args.args[0], str(self.ext.uuid))

        # The second pass observed last_synced_at parked at claim_token
        # (now + DISPATCH_LOCK_HORIZON), well past the 900s due window.
        from django.utils import timezone

        self.ext.refresh_from_db()
        self.assertIsNotNone(self.ext.last_synced_at)
        self.assertGreater(self.ext.last_synced_at, timezone.now())

    def test_dispatcher_rolls_back_claim_on_publish_failure(self):
        # When sync_external_calendar_task.delay() raises (e.g. broker is
        # down), the dispatcher must roll back its claim so the row stays
        # due for the next pass instead of being parked at now + 1h. The
        # exception must also be swallowed so the loop keeps processing
        # other due rows.
        from datetime import timedelta

        from django.utils import timezone

        cal_b = Calendar.objects.create(name="Second Cal", owner=self.user)
        ext_b = ExternalCalendar.objects.create(
            calendar=cal_b,
            url="https://example.com/feed-b.ics",
        )
        # Both rows are due - self.ext via IS NULL, ext_b via < threshold.
        original_b = timezone.now() - timedelta(hours=1)
        ExternalCalendar.objects.filter(pk=ext_b.pk).update(last_synced_at=original_b)

        with patch(
            "workspace.calendar.tasks.sync_external_calendar_task.delay",
            side_effect=[Exception("broker unavailable"), None],
        ) as mock_delay:
            from workspace.calendar.tasks import sync_all_external_calendars

            sync_all_external_calendars()  # must not raise

        # Loop kept going after the first failure and tried the second row.
        self.assertEqual(mock_delay.call_count, 2)

        # Exactly one row was rolled back (matches its pre-claim state) and
        # exactly one is parked in the future (successful claim).
        self.ext.refresh_from_db()
        ext_b.refresh_from_db()
        now = timezone.now()
        rolled_back = sum(
            [
                self.ext.last_synced_at is None,
                ext_b.last_synced_at is not None and ext_b.last_synced_at <= now,
            ]
        )
        claimed = sum(
            [
                self.ext.last_synced_at is not None and self.ext.last_synced_at > now,
                ext_b.last_synced_at is not None and ext_b.last_synced_at > now,
            ]
        )
        self.assertEqual(rolled_back, 1)
        self.assertEqual(claimed, 1)

    @patch("workspace.calendar.services.ics_sync.sync_external_calendar")
    def test_worker_skips_on_stale_claim_token(self, mock_sync):
        # Celery can redeliver a task after the first worker has already
        # committed (lost ack, worker death, etc.). The second worker
        # arrives with the dispatcher's claim_token, but the row's
        # last_synced_at has been finalized by the first worker - so the
        # CAS predicate matches zero rows and the worker bails before
        # re-fetching the feed.
        from datetime import timedelta

        from django.utils import timezone

        from workspace.calendar.tasks import sync_external_calendar_task
        from workspace.common.celery_claim import DISPATCH_LOCK_HORIZON

        # Simulate the dispatcher's claim, then the first worker
        # committing a fresh last_synced_at.
        claim_token = timezone.now() + DISPATCH_LOCK_HORIZON
        ExternalCalendar.objects.filter(pk=self.ext.pk).update(
            last_synced_at=timezone.now() - timedelta(seconds=1),
        )

        # Duplicate redelivery: same claim_token, but the row's
        # last_synced_at no longer matches it.
        sync_external_calendar_task(str(self.ext.uuid), claim_token.isoformat())

        # No sync happened.
        mock_sync.assert_not_called()

    @patch("workspace.calendar.services.ics_sync.sync_external_calendar")
    def test_worker_with_matching_claim_token_proceeds(self, mock_sync):
        # The happy path: the dispatcher claimed the row, the worker
        # arrives with the matching token, finalizes the claim with the
        # current time, and runs the sync.
        from django.utils import timezone

        from workspace.calendar.tasks import sync_external_calendar_task
        from workspace.common.celery_claim import DISPATCH_LOCK_HORIZON

        claim_token = timezone.now() + DISPATCH_LOCK_HORIZON
        ExternalCalendar.objects.filter(pk=self.ext.pk).update(
            last_synced_at=claim_token,
        )

        sync_external_calendar_task(str(self.ext.uuid), claim_token.isoformat())

        mock_sync.assert_called_once()
        # last_synced_at was advanced to ~now by the CAS (well below the
        # claim_token horizon), so the next dispatcher pass within 900s
        # still won't re-fire it.
        self.ext.refresh_from_db()
        self.assertLess(self.ext.last_synced_at, claim_token)


# ─── API Tests ──────────────────────────────────────────────


class ExternalCalendarAPITests(APITestCase):
    """Creating a calendar with a feed sends its first sync. What the API
    answers about an external calendar is in ``test_calendars_api``."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="api_user",
            email="api@test.com",
            password="pass123",
        )
        self.url = "/api/v1/calendars"

    @patch("workspace.calendar.services.calendars.sync_external_calendar_task")
    def test_the_first_sync_is_sent_once_the_calendar_is_committed(self, mock_task):
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks() as callbacks:
            resp = self.client.post(
                self.url,
                {
                    "source_url": "https://example.com/feed.ics",
                    "name": "My External",
                    "color": "blue",
                },
            )
        # A worker starting before the commit would find no such calendar.
        mock_task.apply_async.assert_not_called()
        for callback in callbacks:
            callback()
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertEqual(resp.data["name"], "My External")
        self.assertTrue(resp.data["is_external"])
        ext = ExternalCalendar.objects.get(calendar__owner=self.user)
        mock_task.apply_async.assert_called_once_with(
            [str(ext.uuid)], priority=INTERACTIVE_PRIORITY
        )

    @patch("workspace.calendar.services.calendars.sync_external_calendar_task")
    def test_create_survives_a_first_sync_that_cannot_be_sent(self, mock_task):
        mock_task.apply_async.side_effect = RuntimeError("broker down")
        self.client.force_authenticate(self.user)

        with self.assertLogs(level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(
                    self.url,
                    {"source_url": "https://example.com/feed.ics", "name": "Feed"},
                )

        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertTrue(
            ExternalCalendar.objects.filter(calendar__owner=self.user).exists()
        )

    @patch("workspace.calendar.services.calendars.sync_external_calendar_task")
    def test_a_manual_sync_jumps_the_queue(self, mock_task):
        cal = Calendar.objects.create(name="SyncMe", owner=self.user)
        ext = ExternalCalendar.objects.create(
            calendar=cal, url="https://example.com/sync.ics"
        )

        self.client.force_authenticate(self.user)
        resp = self.client.post(f"{self.url}/{cal.uuid}/sync")
        self.assertEqual(resp.status_code, http_status.HTTP_202_ACCEPTED)
        mock_task.apply_async.assert_called_once_with(
            [str(ext.uuid)], priority=INTERACTIVE_PRIORITY
        )


# ─── Event Card View Tests ───────────────────────────────────


class EventCardExternalTests(TestCase):
    """Verify the event-card partial shows the external organiser."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="card_user",
            email="card@test.com",
            password="pass123",
        )
        self.cal = Calendar.objects.create(name="Feed", owner=self.user)
        ExternalCalendar.objects.create(
            calendar=self.cal,
            url="https://example.com/c.ics",
        )

    def test_event_card_shows_external_organizer(self):
        from django.utils import timezone

        event = Event.objects.create(
            calendar=self.cal,
            title="Synced",
            owner=self.user,
            start=timezone.now(),
            end=timezone.now(),
            external_organizer="boss@ext.com",
            ical_uid="card@x",
        )
        self.client.force_login(self.user)
        resp = self.client.get(f"/calendar/events/{event.pk}/card")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"boss@ext.com", resp.content)
        self.assertNotIn(b"card_user", resp.content)  # no workspace username shown

    def test_event_card_falls_back_to_calendar_name(self):
        from django.utils import timezone

        self.cal.name = "Fallback Anchor Calendar 12345"
        self.cal.save(update_fields=["name"])
        event = Event.objects.create(
            calendar=self.cal,
            title="Anonymous Sync",
            owner=self.user,
            start=timezone.now(),
            end=timezone.now(),
            external_organizer="",
            ical_uid="card2@x",
        )
        self.client.force_login(self.user)
        resp = self.client.get(f"/calendar/events/{event.pk}/card")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Fallback Anchor Calendar 12345", resp.content)
        self.assertNotIn(b"boss@ext.com", resp.content)

    def test_event_card_native_shows_owner_username(self):
        """A native (non-external) event shows the workspace owner's username."""
        from django.utils import timezone

        native_cal = Calendar.objects.create(name="Native Cal", owner=self.user)
        event = Event.objects.create(
            calendar=native_cal,
            title="Native Event",
            owner=self.user,
            start=timezone.now(),
            end=timezone.now(),
        )
        self.client.force_login(self.user)
        resp = self.client.get(f"/calendar/events/{event.pk}/card")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"card_user", resp.content)  # owner username rendered


# ─── Server-side request forgery ───────────────────────────

PUBLIC = "93.184.216.34"


def _redirect_to(location):
    return (
        "HTTP/1.1 302 Found\r\n"
        f"Location: {location}\r\n"
        "Content-Length: 0\r\nConnection: close\r\n\r\n"
    ).encode()


class FeedUrlGuardTests(TestCase):
    """The real HTTP client and guard, with only DNS and TCP replaced."""

    def setUp(self):
        self.user = User.objects.create_user(username="ssrf", password="pass123")
        self.calendar = Calendar.objects.create(name="Feed", owner=self.user)
        self.ext = ExternalCalendar.objects.create(
            calendar=self.calendar, url="https://feeds.example.org/cal.ics"
        )

    def _sync(self, answers, response):
        from workspace.calendar.tasks import sync_external_calendar_task

        with FakeNetwork(answers, response=response) as net:
            with self.assertRaises(UnsafeUrl):
                sync_external_calendar_task(str(self.ext.uuid))
        self.ext.refresh_from_db()
        return net

    def test_a_name_resolving_to_a_private_address_is_never_dialed(self):
        # The name of another Compose service, say.
        net = self._sync(
            {"feeds.example.org": [["172.18.0.4"]]},
            http_response(200, ICS_FEED.encode(), "text/calendar"),
        )
        self.assertEqual(net.dialed, [])
        self.assertIn("private network", self.ext.last_error)
        self.assertFalse(Event.objects.filter(calendar=self.calendar).exists())

    def test_a_redirect_to_an_internal_address_is_not_followed(self):
        answers = {"feeds.example.org": [[PUBLIC]], "redis": [["10.0.0.7"]]}
        net = self._sync(answers, _redirect_to("http://redis:6379/"))
        self.assertEqual(net.dialed, [(PUBLIC, 443)])
        self.assertIn("private network", self.ext.last_error)

    def test_a_literal_private_address_is_refused_before_any_lookup(self):
        self.ext.url = "http://169.254.169.254/latest/meta-data/"
        self.ext.save(update_fields=["url"])
        net = self._sync({}, http_response(200, b"secret", "text/plain"))
        self.assertEqual((net.lookups, net.dialed), ([], []))

    def test_the_remote_answer_never_reaches_last_error(self):
        from workspace.calendar.tasks import sync_external_calendar_task

        body = b"redis_version:7.2.4 internal detail"
        with FakeNetwork(
            {"feeds.example.org": [[PUBLIC]]},
            response=http_response(500, body, "text/plain"),
        ):
            with self.assertRaises(Exception):
                sync_external_calendar_task(str(self.ext.uuid))
        self.ext.refresh_from_db()
        self.assertEqual(
            self.ext.last_error, "The feed server answered with HTTP status 500."
        )

    def test_a_feed_past_the_size_cap_is_refused(self):
        from workspace.calendar.tasks import sync_external_calendar_task

        with (
            patch("workspace.calendar.services.ics_sync.MAX_FEED_BYTES", 64),
            FakeNetwork(
                {"feeds.example.org": [[PUBLIC]]},
                response=http_response(200, ICS_FEED.encode(), "text/calendar"),
            ),
            self.assertRaises(Exception),
        ):
            sync_external_calendar_task(str(self.ext.uuid))
        self.ext.refresh_from_db()
        self.assertIn("larger than", self.ext.last_error)
        self.assertFalse(Event.objects.filter(calendar=self.calendar).exists())

    def test_a_public_feed_still_syncs(self):
        with FakeNetwork(
            {"feeds.example.org": [[PUBLIC]]},
            response=http_response(200, ICS_FEED.encode(), "text/calendar"),
        ) as net:
            sync_external_calendar(self.ext)
        self.assertEqual(net.dialed, [(PUBLIC, 443)])
        self.assertEqual(Event.objects.filter(calendar=self.calendar).count(), 2)


class FeedSubscriptionUrlTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="sub", password="pass123")
        self.client.force_authenticate(self.user)

    def test_an_internal_address_is_refused_at_subscription(self):
        for url in (
            "http://127.0.0.1:6379/",
            "http://localhost:8000/admin/",
            "http://10.0.0.5/feed.ics",
        ):
            with self.subTest(url=url):
                resp = self.client.post(
                    "/api/v1/calendars",
                    {"source_url": url, "name": "Internal"},
                    format="json",
                )
                self.assertEqual(resp.status_code, 400)
                self.assertIn("source_url", resp.json())
        self.assertFalse(ExternalCalendar.objects.exists())
        self.assertFalse(Calendar.objects.exists())
