"""The agenda: GET /api/v1/events with a `start` and no `end`.

The list of what starts from an instant on has no end while a series
repeats, so it is read a page at a time: `limit` and `offset` over a bare
array, the `X-Has-More` header saying whether a row follows. Pages of one
`start` read it; the page itself reads on from the last event it holds
(``AgendaReadOnTests``), which costs about a page however deep.
"""

import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from workspace.calendar.models import Calendar, Event, EventMember
from workspace.calendar.services import event_listing
from workspace.calendar.services.event_listing import AGENDA_DEPTH
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.users.services.settings import set_setting

User = get_user_model()


def _until(dt):
    """RFC 5545 UNTIL token for an aware datetime, in UTC."""
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


class AgendaMixin:
    """Common setup for the agenda tests."""

    url = "/api/v1/events"

    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner",
            email="owner@test.com",
            password="pass123",
        )
        self.other = User.objects.create_user(
            username="other",
            email="other@test.com",
            password="pass123",
        )
        self.cal = Calendar.objects.create(name="Work", owner=self.owner)
        self.client.force_authenticate(self.owner)

    def _iso(self, dt):
        return dt.isoformat()

    def _get_agenda(self, start, **extra):
        params = {"start": self._iso(start), "limit": 20, **extra}
        return self.client.get(self.url, params)

    def _starts(self, resp):
        return [datetime.fromisoformat(e["start"]) for e in resp.data]

    def _make_event(self, title, start, end=None, calendar=None):
        return Event.objects.create(
            calendar=calendar or self.cal,
            owner=self.owner,
            title=title,
            start=start,
            end=end or start + timedelta(hours=1),
        )


class AgendaEmptyTests(AgendaMixin, APITestCase):
    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(user=None)  # clear auth
        now = timezone.now()
        resp = self._get_agenda(start=now)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_empty_database_returns_empty_page(self):
        now = timezone.now()
        resp = self._get_agenda(start=now)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, [])
        self.assertEqual(resp["X-Has-More"], "false")


class AgendaNonRecurringTests(AgendaMixin, APITestCase):
    def test_fewer_than_limit_returns_all(self):
        now = timezone.now()
        for i in range(5):
            self._make_event(f"E{i}", now + timedelta(days=i + 1))
        resp = self._get_agenda(start=now)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 5)
        self.assertEqual(resp["X-Has-More"], "false")

    def test_exact_limit_has_no_next_page(self):
        now = timezone.now()
        for i in range(20):
            self._make_event(f"E{i}", now + timedelta(days=i + 1))
        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 20)
        self.assertEqual(resp["X-Has-More"], "false")

    def test_pagination(self):
        now = timezone.now()
        for i in range(30):
            self._make_event(f"E{i:02d}", now + timedelta(days=i + 1))

        resp1 = self._get_agenda(start=now)
        self.assertEqual(
            [e["title"] for e in resp1.data], [f"E{i:02d}" for i in range(20)]
        )
        self.assertEqual(resp1["X-Has-More"], "true")

        resp2 = self._get_agenda(start=now, offset=20)
        self.assertEqual(
            [e["title"] for e in resp2.data], [f"E{i:02d}" for i in range(20, 30)]
        )
        self.assertEqual(resp2["X-Has-More"], "false")

    def test_past_events_excluded(self):
        now = timezone.now()
        for i in range(10):
            self._make_event(f"Past{i}", now - timedelta(days=i + 1))
        for i in range(5):
            self._make_event(f"Future{i}", now + timedelta(days=i + 1))
        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 5)
        for e in resp.data:
            self.assertTrue(e["title"].startswith("Future"))

    def test_limit_param_respected(self):
        now = timezone.now()
        for i in range(10):
            self._make_event(f"E{i}", now + timedelta(days=i + 1))
        resp = self._get_agenda(start=now, limit=3)
        self.assertEqual(len(resp.data), 3)
        self.assertEqual(resp["X-Has-More"], "true")

    def test_a_limit_past_the_maximum_is_refused(self):
        resp = self._get_agenda(start=timezone.now(), limit=1001)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(resp.data), ["limit"])

    def test_the_agenda_is_read_to_a_fixed_depth_from_one_start(self):
        """The work of a page grows with its offset: past the depth, the
        reader moves `start` forward instead."""
        now = timezone.now()
        deepest = self._get_agenda(start=now, limit=20, offset=AGENDA_DEPTH - 20)
        self.assertEqual(deepest.status_code, status.HTTP_200_OK)
        past = self._get_agenda(start=now, limit=20, offset=AGENDA_DEPTH - 19)
        self.assertEqual(past.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(past.data), ["offset"])
        # A window has an end: it is read whole whatever the offset.
        window = self._get_agenda(
            start=now, end=self._iso(now + timedelta(days=1)), offset=10**9
        )
        self.assertEqual(window.status_code, status.HTTP_200_OK)

    def test_events_sorted_by_start_ascending(self):
        now = timezone.now()
        # Create in non-sorted order
        self._make_event("C", now + timedelta(days=3))
        self._make_event("A", now + timedelta(days=1))
        self._make_event("B", now + timedelta(days=2))
        resp = self._get_agenda(start=now)
        titles = [e["title"] for e in resp.data]
        self.assertEqual(titles, ["A", "B", "C"])


class AgendaRecurringTests(AgendaMixin, APITestCase):
    """Edge cases for recurring event expansion in the agenda."""

    def _make_weekly(self, start, rec_end=None, title="Weekly"):
        event = Event(
            calendar=self.cal,
            owner=self.owner,
            title=title,
            start=start,
            end=start + timedelta(hours=1),
        )
        rule = "RRULE:FREQ=WEEKLY"
        if rec_end:
            rule += f";UNTIL={_until(rec_end)}"
        apply_rule(event, rule)
        event.save()
        return event

    def test_recurring_weekly_future_master(self):
        """Weekly master starting tomorrow → 20 occurrences, and a 21st to
        come. Each names its series and its slot."""
        now = timezone.now().replace(microsecond=0)
        master = self._make_weekly(start=now + timedelta(days=1))
        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 20)
        self.assertEqual(resp["X-Has-More"], "true")
        self.assertEqual({e["uuid"] for e in resp.data}, {str(master.uuid)})
        self.assertEqual(
            [datetime.fromisoformat(e["original_start"]) for e in resp.data],
            [master.start + timedelta(weeks=week) for week in range(20)],
        )

    def test_a_series_is_paged_through_like_any_list(self):
        now = timezone.now().replace(microsecond=0)
        master = self._make_weekly(start=now + timedelta(days=1))
        second = self._get_agenda(start=now, limit=5, offset=5)
        self.assertEqual(
            self._starts(second),
            [master.start + timedelta(weeks=week) for week in range(5, 10)],
        )
        self.assertEqual(second["X-Has-More"], "true")

    def test_recurring_master_in_past(self):
        """Master with start 1 year ago, no recurrence_end → 20 FUTURE
        occurrences returned. Master itself not in list; no occ has start < now."""
        now = timezone.now().replace(microsecond=0)
        self._make_weekly(start=now - timedelta(days=365))
        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 20)
        for start in self._starts(resp):
            self.assertGreaterEqual(start, now)

    def test_recurring_master_in_past_with_exception(self):
        """Past master + materialized exception next week.
        The exception appears in the list; the virtual occurrence at that
        original_start is skipped (no duplicate)."""
        now = timezone.now().replace(microsecond=0)
        master = self._make_weekly(start=now - timedelta(days=365))

        # Find a future occurrence datetime produced by rrule to pin the exception
        from workspace.calendar.recurrence import next_occurrences_after

        future_occs = list(next_occurrences_after(master, after=now, limit=2))
        target_occ = future_occs[0]

        Event.objects.create(
            calendar=self.cal,
            owner=self.owner,
            title="Moved meeting",
            start=target_occ + timedelta(hours=2),  # moved 2 hours later
            end=target_occ + timedelta(hours=3),
            recurrence_parent=master,
            original_start=target_occ,
        )

        resp = self._get_agenda(start=now)
        titles = [e["title"] for e in resp.data]
        self.assertIn("Moved meeting", titles)
        # The count is still 20 (exception replaced the virtual occurrence)
        self.assertEqual(len(resp.data), 20)
        # Nothing is drawn at the slot it was moved from: no duplicate.
        self.assertNotIn(target_occ, self._starts(resp))
        moved = next(e for e in resp.data if e["title"] == "Moved meeting")
        self.assertEqual(moved["uuid"], str(master.uuid))
        self.assertEqual(datetime.fromisoformat(moved["original_start"]), target_occ)
        self.assertTrue(moved["is_exception"])

    def test_recurring_master_in_past_with_cancelled(self):
        """Past master + a cancelled exception → that date is skipped entirely,
        list still contains 20 events (next occurrences fill the gap)."""
        now = timezone.now().replace(microsecond=0)
        master = self._make_weekly(start=now - timedelta(days=365))

        from workspace.calendar.recurrence import next_occurrences_after

        future_occs = list(next_occurrences_after(master, after=now, limit=2))
        cancelled_occ = future_occs[0]

        Event.objects.create(
            calendar=self.cal,
            owner=self.owner,
            title="Cancelled occurrence",
            start=cancelled_occ,
            end=cancelled_occ + timedelta(hours=1),
            recurrence_parent=master,
            original_start=cancelled_occ,
            is_cancelled=True,
        )

        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 20)
        # Ensure cancelled title not in list
        titles = [e["title"] for e in resp.data]
        self.assertNotIn("Cancelled occurrence", titles)
        # Ensure no event is at the cancelled occ start
        self.assertNotIn(cancelled_occ, self._starts(resp))

    def test_recurring_respects_recurrence_end(self):
        """Weekly master, recurrence_end at week 4 → exactly 5 occurrences
        (weeks 0..4), and nothing after them."""
        now = timezone.now().replace(microsecond=0)
        self._make_weekly(
            start=now + timedelta(days=1),
            rec_end=now + timedelta(weeks=4, days=1, hours=1),
        )
        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 5)
        self.assertEqual(resp["X-Has-More"], "false")

    def test_recurring_monthly_stride(self):
        """Monthly master → correct strides across months."""
        now = timezone.now().replace(day=1, hour=10, minute=0, second=0, microsecond=0)
        event = Event(
            calendar=self.cal,
            owner=self.owner,
            title="Monthly",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(event, "RRULE:FREQ=MONTHLY")
        event.save()
        resp = self._get_agenda(start=now)
        events = resp.data
        self.assertEqual(len(events), 20)
        # sanity: first and last span roughly 19 months
        from dateutil.parser import parse as _p

        span_days = (_p(events[-1]["start"]) - _p(events[0]["start"])).days
        self.assertGreater(span_days, 18 * 28)

    def test_recurring_interval_respected(self):
        """Bi-weekly master → 14-day stride between consecutive occurrences."""
        now = timezone.now().replace(microsecond=0)
        event = Event(
            calendar=self.cal,
            owner=self.owner,
            title="BiWeekly",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(event, "RRULE:FREQ=WEEKLY;INTERVAL=2")
        event.save()
        resp = self._get_agenda(start=now)
        from dateutil.parser import parse as _p

        events = resp.data
        diff = _p(events[1]["start"]) - _p(events[0]["start"])
        self.assertEqual(diff, timedelta(days=14))

    def test_mixed_sort(self):
        """Non-recurring events and recurring occurrences merged sorted by start."""
        now = timezone.now().replace(microsecond=0)
        # Non-recurring at day 2, 4, 6
        self._make_event("N2", now + timedelta(days=2))
        self._make_event("N4", now + timedelta(days=4))
        self._make_event("N6", now + timedelta(days=6))
        # Daily recurring from day 1 → day 1, 2, 3, 4, 5, 6, ...
        event = Event(
            calendar=self.cal,
            owner=self.owner,
            title="Daily",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(event, "RRULE:FREQ=DAILY")
        event.save()
        resp = self._get_agenda(start=now)
        starts = self._starts(resp)
        self.assertEqual(starts, sorted(starts))
        # Two rows at one instant keep the order of their creation.
        self.assertEqual(
            [e["title"] for e in resp.data][:6],
            ["Daily", "N2", "Daily", "Daily", "N4", "Daily"],
        )

    def test_all_day_event_sorts_with_timed_events(self):
        """An all-day event serializes its start as a bare date, which parses
        naive; merging it with a timed (aware) event must not blow up."""
        now = timezone.now().replace(microsecond=0)
        self._make_event("Timed", now + timedelta(days=1))
        day = (now + timedelta(days=2)).replace(hour=0, minute=0, second=0)
        Event.objects.create(
            calendar=self.cal,
            owner=self.owner,
            title="All day",
            start=day,
            end=day + timedelta(days=1),
            all_day=True,
        )
        resp = self._get_agenda(start=now)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([e["title"] for e in resp.data], ["Timed", "All day"])

    def test_cancelled_at_sentinel_position_still_announces_a_next_page(self):
        """Regression: if a cancelled occurrence falls at position limit+1
        (the row read to know whether a page follows), `X-Has-More` must
        still be true because the series continues beyond. Naively walking
        exactly `limit + 1` slots and filtering would end the list there."""
        now = timezone.now().replace(microsecond=0)
        master = self._make_weekly(start=now - timedelta(days=365))

        # Find the 21st future occurrence (position limit+1 = index 20)
        from workspace.calendar.recurrence import next_occurrences_after

        future_occs = list(next_occurrences_after(master, after=now, limit=22))
        sentinel_occ = future_occs[20]  # the 21st

        Event.objects.create(
            calendar=self.cal,
            owner=self.owner,
            title="Cancelled at sentinel",
            start=sentinel_occ,
            end=sentinel_occ + timedelta(hours=1),
            recurrence_parent=master,
            original_start=sentinel_occ,
            is_cancelled=True,
        )

        resp = self._get_agenda(start=now)
        self.assertEqual(len(resp.data), 20)
        self.assertEqual(
            resp["X-Has-More"],
            "true",
            msg="A cancelled occurrence at the sentinel position ended the list",
        )


class AgendaFiltersTests(AgendaMixin, APITestCase):
    """Filter params: calendar, include_declined. Plus access control."""

    def test_calendar_filter_non_recurring(self):
        now = timezone.now()
        cal2 = Calendar.objects.create(name="Other", owner=self.owner)
        self._make_event("InCal1", now + timedelta(days=1), calendar=self.cal)
        self._make_event("InCal2", now + timedelta(days=2), calendar=cal2)

        resp = self._get_agenda(start=now, calendar=str(self.cal.pk))
        titles = [e["title"] for e in resp.data]
        self.assertEqual(titles, ["InCal1"])

    def test_calendar_filter_recurring(self):
        """Recurring master on an excluded calendar → its occurrences do not
        leak into a filtered request."""
        now = timezone.now()
        cal2 = Calendar.objects.create(name="Other", owner=self.owner)
        event = Event(
            calendar=cal2,
            owner=self.owner,
            title="ExcludedWeekly",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(event, "RRULE:FREQ=WEEKLY")
        event.save()

        resp = self._get_agenda(start=now, calendar=str(self.cal.pk))
        titles = [e["title"] for e in resp.data]
        self.assertNotIn("ExcludedWeekly", titles)

    def test_an_unseen_calendar_lists_nothing(self):
        now = timezone.now()
        foreign = Calendar.objects.create(name="Foreign", owner=self.other)
        Event.objects.create(
            calendar=foreign,
            owner=self.other,
            title="NotYours",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )

        resp = self._get_agenda(start=now, calendar=str(foreign.pk))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_malformed_calendar_is_rejected(self):
        resp = self._get_agenda(start=timezone.now(), calendar="not-a-uuid")
        self.assertEqual(resp.status_code, 400)

    def test_invitations_are_listed_with_the_calendars_under_none(self):
        """What the page asks for: the calendars ticked, and `none` for the
        events one is only invited to, which sit in no calendar of theirs."""
        now = timezone.now()
        self._make_event("Mine", now + timedelta(days=1))
        other_cal = Calendar.objects.create(name="Other", owner=self.other)
        invited = Event.objects.create(
            calendar=other_cal,
            owner=self.other,
            title="InvitedToThis",
            start=now + timedelta(days=2),
        )
        EventMember.objects.create(event=invited, user=self.owner)

        ticked = self._get_agenda(start=now, calendar=f"{self.cal.pk},none")
        self.assertEqual([e["title"] for e in ticked.data], ["Mine", "InvitedToThis"])
        alone = self._get_agenda(start=now, calendar=str(self.cal.pk))
        self.assertEqual([e["title"] for e in alone.data], ["Mine"])

    def test_an_invitation_to_a_series_lists_its_occurrences_like_the_grid(self):
        now = timezone.now()
        other_cal = Calendar.objects.create(name="Other", owner=self.other)
        series = Event(
            calendar=other_cal,
            owner=self.other,
            title="InvitedWeekly",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(series, "RRULE:FREQ=WEEKLY;COUNT=3")
        series.save()
        EventMember.objects.create(event=series, user=self.owner)

        ticked = f"{self.cal.pk},none"
        agenda = self._get_agenda(start=now, calendar=ticked)
        self.assertEqual([e["title"] for e in agenda.data], ["InvitedWeekly"] * 3)
        grid = self._get_agenda(
            start=now, end=self._iso(now + timedelta(days=30)), calendar=ticked
        )
        self.assertEqual(self._starts(agenda), self._starts(grid))

    def test_declined_events_are_left_out_by_default(self):
        """An event where the user is a declined member is excluded by default."""
        now = timezone.now()
        other_cal = Calendar.objects.create(name="Other", owner=self.other)
        event = Event.objects.create(
            calendar=other_cal,
            owner=self.other,
            title="InvitedToThis",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        EventMember.objects.create(
            event=event,
            user=self.owner,
            status=EventMember.Status.DECLINED,
        )

        resp = self._get_agenda(start=now)
        titles = [e["title"] for e in resp.data]
        self.assertNotIn("InvitedToThis", titles)

    def test_include_declined_lists_them(self):
        now = timezone.now()
        other_cal = Calendar.objects.create(name="Other", owner=self.other)
        event = Event.objects.create(
            calendar=other_cal,
            owner=self.other,
            title="InvitedToThis",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        EventMember.objects.create(
            event=event,
            user=self.owner,
            status=EventMember.Status.DECLINED,
        )

        resp = self._get_agenda(start=now, include_declined="true")
        titles = [e["title"] for e in resp.data]
        self.assertIn("InvitedToThis", titles)

    def test_declined_recurring(self):
        """Recurring master the user has declined → occurrences left out
        unless include_declined asks for them."""
        now = timezone.now()
        other_cal = Calendar.objects.create(name="Other", owner=self.other)
        master = Event(
            calendar=other_cal,
            owner=self.other,
            title="DeclinedWeekly",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )
        apply_rule(master, "RRULE:FREQ=WEEKLY")
        master.save()
        EventMember.objects.create(
            event=master,
            user=self.owner,
            status=EventMember.Status.DECLINED,
        )

        resp = self._get_agenda(start=now)
        titles = [e["title"] for e in resp.data]
        self.assertNotIn("DeclinedWeekly", titles)

    def test_access_control_other_users_events_not_visible(self):
        """Owner A requests agenda; calendar owned by user B that A has no
        membership on → none of B's events appear."""
        now = timezone.now()
        b_cal = Calendar.objects.create(name="B", owner=self.other)
        Event.objects.create(
            calendar=b_cal,
            owner=self.other,
            title="BsPrivateEvent",
            start=now + timedelta(days=1),
            end=now + timedelta(days=1, hours=1),
        )

        resp = self._get_agenda(start=now)
        titles = [e["title"] for e in resp.data]
        self.assertNotIn("BsPrivateEvent", titles)


class AgendaPagingStabilityTests(AgendaMixin, APITestCase):
    def _walk(self, start, limit):
        """Every title the agenda serves, page after page, as served."""
        titles = []
        for number in range(40):
            resp = self._get_agenda(start=start, limit=limit, offset=number * limit)
            titles += [e["title"] for e in resp.data]
            if resp["X-Has-More"] == "false":
                break
        else:
            self.fail(f"the pages never reached the end: {titles}")
        return titles

    def test_pages_cover_every_event_once_in_order(self):
        now = timezone.now()
        for i in range(30):
            self._make_event(f"E{i:02d}", now + timedelta(hours=i + 1))

        self.assertEqual(self._walk(now, 10), [f"E{i:02d}" for i in range(30)])

    def test_tied_events_beyond_a_page_are_each_served_once(self):
        """More events share one start than a page holds: the order needs a
        tie-break that holds from one page to the next, or one of them would
        be served twice and another never."""
        now = timezone.now().replace(microsecond=0)
        tied = now + timedelta(days=1)
        for title in ("A", "B", "C"):
            self._make_event(title, tied)
        self._make_event("D", tied + timedelta(hours=1))

        titles = self._walk(now, 1)

        self.assertEqual(sorted(titles[:3]), ["A", "B", "C"])
        self.assertEqual(titles[3:], ["D"])

    def test_tie_within_page(self):
        """Three events sharing the same start → all appear in the same page."""
        now = timezone.now().replace(microsecond=0)
        tied = now + timedelta(days=1)
        self._make_event("A", tied)
        self._make_event("B", tied)
        self._make_event("C", tied)

        resp = self._get_agenda(start=now)
        titles = sorted(e["title"] for e in resp.data)
        self.assertEqual(titles, ["A", "B", "C"])

    def test_tie_at_page_boundary(self):
        """Events 20 and 21 share the same start: one closes the first page,
        the other opens the second."""
        now = timezone.now().replace(microsecond=0)
        for i in range(19):
            self._make_event(f"E{i:02d}", now + timedelta(hours=i + 1))
        tied = now + timedelta(hours=20)
        self._make_event("E19", tied)
        self._make_event("E20", tied)

        resp1 = self._get_agenda(start=now)
        self.assertEqual(len(resp1.data), 20)
        self.assertEqual(resp1["X-Has-More"], "true")

        resp2 = self._get_agenda(start=now, offset=20)
        self.assertEqual(len(resp2.data), 1)
        titles = [e["title"] for e in [*resp1.data, *resp2.data]]
        self.assertEqual(sorted(titles), [f"E{i:02d}" for i in range(21)])


def read_on(held, start, tz):
    """Where the agenda reads on from after *held*, read from *start*:
    ``start`` and ``offset``, as ``_agendaResume`` in ``calendar_events.js``
    works them out.

    The start of the last event held, a bare day for an all-day one - save
    an all-day one of the day *start* falls on, whose day starts before it.
    As offset, the events held that the list from there takes in again: an
    all-day one from that day on, a timed one from that instant on.
    """
    last = held[-1]

    def day_of(value):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        return datetime.fromisoformat(value).astimezone(tz).date()

    if last["is_all_day"] and day_of(last["start"]) == day_of(start):
        resume = start
    else:
        resume = last["start"]

    def taken_in(row):
        if day_of(row["start"]) < day_of(resume):
            return False
        if row["is_all_day"] or re.fullmatch(r"\d{4}-\d{2}-\d{2}", resume):
            return True
        return datetime.fromisoformat(row["start"]) >= datetime.fromisoformat(resume)

    return resume, sum(1 for row in held if taken_in(row))


def _key(row):
    return (row["uuid"], row["original_start"], row["start"], row["title"])


class AgendaReadOnTests(APITestCase):
    """The agenda reads on from the last event it holds rather than
    counting an offset from the instant it opened at: each page then costs
    about a page, and the pages still add up to one long read."""

    url = "/api/v1/events"

    def setUp(self):
        self.user = User.objects.create_user(username="reader", password="pw")
        self.cal = Calendar.objects.create(name="Work", owner=self.user)

    def tearDown(self):
        cache.clear()

    def _as_reader_in(self, tz):
        set_setting(self.user, "core", "timezone", tz.key)
        self.client.force_login(self.user)

    def _event(self, title, start, end=None, **fields):
        return Event.objects.create(
            calendar=self.cal,
            owner=self.user,
            title=title,
            start=start,
            end=end,
            **fields,
        )

    def _series(self, title, start, end, rule, **fields):
        series = Event(
            calendar=self.cal, owner=self.user, title=title, start=start, end=end
        )
        for name, value in fields.items():
            setattr(series, name, value)
        apply_rule(series, rule)
        series.save()
        return series

    def _agenda_in(self, tz):
        """A crowded agenda of the reader's March, opened at 15:00 on the 2nd.

        On the 3rd, four all-day events share the start of the day with a
        timed one at midnight, and four rows share 09:00: more rows at one
        spot than a page holds. A daily series without end began a month
        ago, one of its occurrences moved onto the next day's, another
        cancelled; an all-day series repeats every Tuesday. New York changes
        its clocks on the 8th.
        """

        def at(day, hour=0, minute=0):
            return datetime(2026, 3, day, hour, minute, tzinfo=tz)

        def label(month, day):
            return datetime(2026, month, day, tzinfo=UTC)

        self._event("Earlier today", at(2, 9), at(2, 10))
        self._event("Today", label(3, 2), label(3, 3), all_day=True)
        for name in ("A1", "A2", "A3"):
            self._event(name, label(3, 3), label(3, 4), all_day=True)
        self._event("Midnight", at(3), at(3, 0, 30))
        for name in ("T1", "T2", "T3"):
            self._event(name, at(3, 9), at(3, 10))
        self._event("Evening", at(3, 21), at(3, 23))
        self._event("Trip", label(3, 5), label(3, 8), all_day=True)
        daily = self._series(
            "Daily",
            datetime(2026, 2, 2, 9, tzinfo=tz),
            datetime(2026, 2, 2, 9, 15, tzinfo=tz),
            "RRULE:FREQ=DAILY",
            timezone=tz.key,
        )
        self._series(
            "Bins", label(2, 3), label(2, 4), "RRULE:FREQ=WEEKLY", all_day=True
        )
        self._event(
            "Moved daily",
            at(5, 9),
            at(5, 9, 15),
            recurrence_parent=daily,
            original_start=at(4, 9),
        )
        self._event(
            "Cancelled daily",
            at(6, 9),
            at(6, 9, 15),
            recurrence_parent=daily,
            original_start=at(6, 9),
            is_cancelled=True,
        )
        return at(2, 15)

    def _read(self, start, limit, offset=0):
        resp = self.client.get(
            self.url, {"start": start, "limit": limit, "offset": offset}
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.content)
        return resp.json(), resp["X-Has-More"] == "true"

    def _read_on_walk(self, opened_at, tz, limit, depth):
        """The first *depth* rows, read *limit* at a time from the last one
        held, and the offsets sent on the way."""
        held, offsets = [], []
        start, offset = opened_at.isoformat(), 0
        while len(held) < depth:
            rows, more = self._read(start, limit, offset)
            held += rows
            if not more:
                break
            start, offset = read_on(held, start, tz)
            offsets.append(offset)
        return held[:depth], offsets

    def _assert_pages_add_up_to_one_read(self, opened_at, tz, depth):
        whole, _ = self._read(opened_at.isoformat(), depth)
        for limit in (1, 2, 3):
            with self.subTest(zone=tz.key, limit=limit):
                walked, offsets = self._read_on_walk(opened_at, tz, limit, depth)
                self.assertEqual(
                    [_key(row) for row in walked], [_key(row) for row in whole]
                )
                # The rows skipped are those of the day reached, however deep.
                self.assertLessEqual(max(offsets), 8)
        return [row["title"] for row in whole]

    def _assert_reads_on_in(self, tz):
        self._as_reader_in(tz)
        titles = self._assert_pages_add_up_to_one_read(self._agenda_in(tz), tz, 50)
        self.assertNotIn("Earlier today", titles)
        self.assertNotIn("Cancelled daily", titles)
        self.assertEqual(titles[0], "Today")
        # Rows sharing one spot, in the order their uuids give them.
        self.assertEqual(
            set(titles[1:6]), {"A1", "A2", "A3", "Midnight", "Bins"}, titles
        )
        self.assertEqual(set(titles[6:10]), {"T1", "T2", "T3", "Daily"}, titles)
        self.assertEqual(titles[10:12], ["Evening", "Trip"])

    def test_east_of_utc(self):
        self._assert_reads_on_in(ZoneInfo("Asia/Tokyo"))

    def test_west_of_utc(self):
        self._assert_reads_on_in(ZoneInfo("America/New_York"))

    def test_a_day_whose_midnight_the_clocks_skip_or_repeat(self):
        """A bare day stands for the instant it starts at, even on the day
        a clock change skips its midnight (Santiago) or plays it twice
        (the Azores): refused there, the agenda would stop at that day."""
        for zone, day in (
            ("America/Santiago", date(2026, 9, 6)),
            ("Atlantic/Azores", date(2026, 10, 25)),
        ):
            with self.subTest(zone=zone):
                Event.objects.all().delete()
                tz = ZoneInfo(zone)
                self._as_reader_in(tz)
                eve = datetime.combine(day - timedelta(days=1), datetime.min.time())
                label = datetime(day.year, day.month, day.day, tzinfo=UTC)
                self._event("Eve", label - timedelta(days=1), label, all_day=True)
                for name in ("Day 1", "Day 2"):
                    self._event(name, label, label + timedelta(days=1), all_day=True)
                first_hour = datetime(day.year, day.month, day.day, 1, 30, tzinfo=tz)
                self._event("Small hours", first_hour, first_hour + timedelta(hours=1))
                self._event(
                    "Next day",
                    label + timedelta(days=1),
                    label + timedelta(days=2),
                    all_day=True,
                )
                titles = self._assert_pages_add_up_to_one_read(
                    eve.replace(hour=20, tzinfo=tz), tz, 10
                )
                self.assertEqual(
                    titles, ["Eve", "Day 1", "Day 2", "Small hours", "Next day"]
                )

    def test_reading_on_costs_the_same_however_deep(self):
        """The twentieth page builds as many rows as the second: an offset
        counted from where the agenda opened made each page rebuild every
        row before it."""
        tz = ZoneInfo("Asia/Tokyo")
        self._as_reader_in(tz)
        self._series(
            "Daily",
            datetime(2026, 2, 2, 9, tzinfo=tz),
            datetime(2026, 2, 2, 9, 15, tzinfo=tz),
            "RRULE:FREQ=DAILY",
            timezone=tz.key,
        )
        built = []
        real = event_listing.Listed

        def counted(*fields):
            built[-1] += 1
            return real(*fields)

        held, limit = [], 5
        start, offset = datetime(2026, 3, 2, 15, tzinfo=tz).isoformat(), 0
        with patch.object(event_listing, "Listed", counted):
            for _ in range(20):
                built.append(0)
                rows, _ = self._read(start, limit, offset)
                held += rows
                start, offset = read_on(held, start, tz)

        self.assertEqual(len(held), 100)
        self.assertEqual(built[1:], [built[1]] * 19, built)
        self.assertLessEqual(built[1], limit + 2)
