"""Writes to a recurring series, raced by another connection.

A split that leaves nothing to see before it deletes the old series, on the
strength of what it read there. These tests let another write get as far as
holding its rows, start the split, and commit once the split is seen waiting.

PostgreSQL only: in production SQLite serializes writers with BEGIN IMMEDIATE,
but the test database is a shared-cache in-memory one, whose table locks refuse
a second connection instead of making it wait.
"""

import threading
from datetime import UTC, datetime, timedelta
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TransactionTestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.calendar_objects import store_object
from workspace.calendar.services.event_scope import cancel_event, update_event
from workspace.calendar.services.ical_objects import parse_object, render_object
from workspace.calendar.services.recurrence_rule import apply_rule
from workspace.common.tests.races import another_connection_waits_on_a_lock, in_thread

FIRST = datetime(2026, 1, 5, 9, tzinfo=UTC)
CUT = FIRST + timedelta(weeks=1)


@skipUnless(connection.vendor == "postgresql", "row locks of PostgreSQL")
class SplitRacesACalendarClientTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("alice", password="pw")
        self.calendar = Calendar.objects.create(name="Work", owner=self.user)
        self.series = Event(
            calendar=self.calendar,
            owner=self.user,
            title="Standup",
            start=FIRST,
            end=FIRST + timedelta(hours=1),
            ical_uid="standup",
            dav_name="standup.ics",
        )
        apply_rule(self.series, "RRULE:FREQ=WEEKLY")
        self.series.save()
        # What the client sends back to restore the first occurrence.
        self.restored = parse_object(render_object(self.series))
        cancel_event(self.series, self.user, scope="this", original_start=FIRST)

    def _while_the_client_restores_it(self, split):
        written, outcome = threading.Event(), {}

        def restore():
            try:
                with transaction.atomic():
                    store_object(
                        self.calendar,
                        "standup.ics",
                        self.restored,
                        existing=Event.objects.get(pk=self.series.pk),
                    )
                    written.set()
                    outcome["other_waited"] = another_connection_waits_on_a_lock()
            finally:
                written.set()

        thread = in_thread(restore)
        self.addCleanup(thread.join)
        self.assertTrue(written.wait(10))
        split(Event.objects.get(pk=self.series.pk))
        thread.join()

        self.assertTrue(outcome["other_waited"])
        kept = Event.objects.get(pk=self.series.pk)
        self.assertEqual(kept.start, FIRST)
        self.assertFalse(kept.exceptions.filter(is_cancelled=True).exists())

    def test_editing_the_following_ones_keeps_a_restored_occurrence(self):
        self._while_the_client_restores_it(
            lambda series: update_event(
                series,
                {"title": "Demo"},
                self.user,
                scope="future",
                original_start=CUT,
            )
        )

    def test_deleting_the_following_ones_keeps_a_restored_occurrence(self):
        self._while_the_client_restores_it(
            lambda series: cancel_event(
                series, self.user, scope="future", original_start=CUT
            )
        )
