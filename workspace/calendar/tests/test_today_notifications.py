"""Tests for the today's-events notification cron and its read-on-display path."""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from workspace.calendar.models import Event, EventMember
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.calendar.tasks import notify_today_events
from workspace.notifications.models import Notification
from workspace.users.services.settings import set_setting

from .test_calendar import CalendarTestMixin

User = get_user_model()

# Inside the cron's morning hour for a UTC user (no timezone setting).
MORNING = datetime(2026, 3, 10, 7, 20, tzinfo=UTC)


class TodayEventNotificationMixin(CalendarTestMixin):
    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=MORNING)
        clock.start()
        self.addCleanup(clock.stop)
        super().setUp()
        # The mixin's event is tomorrow; today's tests create their own.

    def tearDown(self):
        cache.clear()

    def _event_today(self, title="Standup", **kwargs):
        # Clamped inside the current local day so the fixture stays valid
        # whenever the suite runs: near midnight "now + 1h" would land on
        # tomorrow, while a fixed hour would already be over by the evening.
        # An already-started event is fine - the cron includes ongoing ones.
        end_of_today = timezone.make_aware(
            datetime.combine(timezone.localdate(), time.max),
            timezone.get_current_timezone(),
        )
        now = timezone.now()
        start = min(now + timedelta(hours=1), end_of_today - timedelta(minutes=30))
        if start + timedelta(minutes=29) <= now:
            # Final minute of the day: the clamped slot is already over, so
            # fall back to an ongoing event capped at end of day.
            start = now - timedelta(minutes=1)
        return Event.objects.create(
            calendar=self.calendar,
            title=title,
            start=start,
            end=min(start + timedelta(minutes=29), end_of_today),
            owner=self.owner,
            **kwargs,
        )

    def _unread(self, user, event=None):
        qs = Notification.objects.filter(
            recipient=user, origin="calendar", read_at__isnull=True
        )
        if event is not None:
            qs = qs.filter(event=event)
        return qs


class NotifyTodayEventsCronTests(TodayEventNotificationMixin, TestCase):
    def test_notifies_owner_of_todays_event(self):
        event = self._event_today()

        notify_today_events()

        notif = self._unread(self.owner, event).get()
        self.assertEqual(notif.title, "Standup")
        self.assertIn("Today at", notif.body)
        self.assertEqual(notif.url, f"/calendar?event={event.uuid}")
        # Informational: badge and bell, never a push.
        self.assertEqual(notif.priority, "low")

    def test_the_time_is_on_the_recipient_s_clock(self):
        self._event_today()
        notify_today_events()
        self.assertEqual(self._unread(self.owner).get().body, "Today at 08:20")

        Notification.objects.all().delete()
        set_setting(self.owner, "core", "time_format", "12h")
        notify_today_events()
        self.assertEqual(self._unread(self.owner).get().body, "Today at 8:20 AM")

    def test_notifies_invited_member(self):
        event = self._event_today()
        EventMember.objects.create(event=event, user=self.member)

        notify_today_events()

        self.assertTrue(self._unread(self.member, event).exists())

    def test_an_invitee_is_notified_when_another_one_declined(self):
        event = self._event_today()
        decliner = User.objects.create_user(username="decliner", password="pass123")
        EventMember.objects.create(
            event=event, user=self.member, status=EventMember.Status.ACCEPTED
        )
        EventMember.objects.create(
            event=event, user=decliner, status=EventMember.Status.DECLINED
        )

        notify_today_events()

        self.assertEqual(self._unread(self.member, event).count(), 1)
        self.assertEqual(self._unread(decliner).count(), 0)

    def test_skips_events_on_other_days(self):
        # self.event (from the mixin) starts tomorrow.
        notify_today_events()

        self.assertFalse(self._unread(self.owner).exists())

    def test_recurring_occurrence_keys_on_the_master_without_url(self):
        start = timezone.now() - timedelta(days=2)
        master = Event(
            calendar=self.calendar,
            title="Daily sync",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(master, "RRULE:FREQ=DAILY")
        master.save()

        notify_today_events()

        notif = self._unread(self.owner, master).get()
        self.assertEqual(notif.url, "")

    def test_rerun_merges_instead_of_stacking(self):
        event = self._event_today()

        notify_today_events()
        notify_today_events()

        self.assertEqual(self._unread(self.owner, event).count(), 1)

    def test_reminder_does_not_repurpose_an_existing_invitation(self):
        event = self._event_today()
        invitation = Notification.objects.create(
            recipient=self.owner,
            origin="calendar",
            icon="i",
            title="You're invited to Standup",
            event=event,
        )

        notify_today_events()

        invitation.refresh_from_db()
        self.assertEqual(invitation.title, "You're invited to Standup")
        # The reminder lands on its own row instead of merging into the
        # invitation - notify_stream only merges within a stream.
        self.assertEqual(self._unread(self.owner, event).count(), 2)


class DisplayedEventsMarkReadTests(TodayEventNotificationMixin, APITestCase):
    url = "/api/v1/events"

    def _range_params(self):
        return {
            "start": (timezone.now() - timedelta(hours=12)).isoformat(),
            "end": (timezone.now() + timedelta(hours=12)).isoformat(),
        }

    def test_range_fetch_settles_displayed_events(self):
        event = self._event_today()
        notify_today_events()
        self.assertTrue(self._unread(self.owner, event).exists())

        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url, self._range_params())

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._unread(self.owner, event).exists())

    def test_range_fetch_resolves_recurring_occurrences_to_the_master(self):
        start = timezone.now() - timedelta(days=2)
        master = Event(
            calendar=self.calendar,
            title="Daily sync",
            start=start,
            end=start + timedelta(hours=1),
            owner=self.owner,
        )
        apply_rule(master, "RRULE:FREQ=DAILY")
        master.save()
        notify_today_events()
        self.assertTrue(self._unread(self.owner, master).exists())

        self.client.force_authenticate(self.owner)
        resp = self.client.get(self.url, self._range_params())

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._unread(self.owner, master).exists())

    def test_range_fetch_leaves_undisplayed_events_unread(self):
        event = self._event_today()
        notify_today_events()

        self.client.force_authenticate(self.owner)
        params = {
            "start": (timezone.now() + timedelta(days=30)).isoformat(),
            "end": (timezone.now() + timedelta(days=31)).isoformat(),
        }
        resp = self.client.get(self.url, params)

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(self._unread(self.owner, event).exists())
