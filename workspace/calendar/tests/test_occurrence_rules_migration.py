import importlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.event_listing import EventListing
from workspace.calendar.services.recurrence_rule import apply_rule

migration = importlib.import_module(
    "workspace.calendar.migrations.0029_occurrences_have_no_rule"
)

User = get_user_model()


class OccurrenceRulesMigrationTests(TestCase):
    def test_an_occurrence_marked_as_a_series_is_listed_again(self):
        owner = User.objects.create_user(username="alice", password="pw12345678")
        calendar = Calendar.objects.create(name="Work", owner=owner)
        start = datetime(2026, 1, 5, 9, tzinfo=UTC)
        rule = "RRULE:FREQ=WEEKLY;COUNT=4"
        slot = start + timedelta(weeks=1)

        def weekly(title, **fields):
            event = Event(
                calendar=calendar, owner=owner, title=title, **{"start": start} | fields
            )
            apply_rule(event, rule)
            event.save()
            return event

        series = weekly("Series")
        occurrence = weekly(
            "Changed", start=slot, recurrence_parent=series, original_start=slot
        )

        def titles():
            listing = EventListing(owner, start=start, end=start + timedelta(weeks=2))
            return [row.data["title"] for row in listing[:10]]

        self.assertEqual(titles(), ["Series"])

        migration.forwards(apps, SimpleNamespace(connection=connection))

        self.assertEqual(titles(), ["Series", "Changed"])
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.recurrence_rule, "")
        self.assertFalse(occurrence.is_recurring)
        self.assertIsNone(occurrence.recurrence_until)
        series.refresh_from_db()
        self.assertEqual(series.recurrence_rule, rule)
        self.assertTrue(series.is_recurring)
        self.assertIsNotNone(series.recurrence_until)
