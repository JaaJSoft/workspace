import importlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

from workspace.calendar.models import Calendar, Event
from workspace.calendar.services.recurrence_rule import parse

migration = importlib.import_module(
    "workspace.calendar.migrations.0027_dense_rules_are_not_series"
)

User = get_user_model()


class DenseRulesMigrationTests(TestCase):
    def test_only_the_series_no_longer_walked_become_plain_events(self):
        owner = User.objects.create_user(username="alice", password="pw12345678")
        calendar = Calendar.objects.create(name="Work", owner=owner)
        start = datetime(2026, 1, 5, 9, tzinfo=UTC)
        for rule in (
            "RRULE:FREQ=HOURLY;INTERVAL=5",
            "RRULE:INTERVAL=5;freq=minutely",
            "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=MONTHLY",
            "FREQ=HOURLY",
            "RRULE:FREQ=DAILY;BYHOUR=9,14;BYSETPOS=1;COUNT=3",
            "RRULE:FREQ=DAILY;BYEASTER=0",
            "RRULE:FREQ=DAILY;BYHOUR=8,9,10,11,12;BYMINUTE=0,10,20,30,40",
            f"RRULE:FREQ=YEARLY;BYYEARDAY={','.join(map(str, range(1, 120)))}",
            "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE;BYSETPOS=1,2,3,4,5,6,7,8,9,10,11",
            "\n".join(["RRULE:FREQ=DAILY;COUNT=2"] * 6),
            "RRULE:FREQ=DAILY",
            "FREQ=WEEKLY;COUNT=4",
            "RRULE:FREQ=DAILY;COUNT=0\nRDATE:20260301T090000Z",
            'RRULE;X-NOTE="FREQ=SECONDLY":FREQ=DAILY;COUNT=2',
            "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            "RRULE:FREQ=DAILY;COUNT=2\nRDATE:20260301T090000Z",
            "RRULE:FREQ=WEEKLY;BYDAY=MO\nEXDATE:20260112T090000Z",
        ):
            Event.objects.create(
                calendar=calendar,
                owner=owner,
                title="Series",
                start=start,
                recurrence_rule=rule,
                is_recurring=True,
                recurrence_until=start + timedelta(days=30),
            )

        migration.forwards(apps, SimpleNamespace(connection=connection))

        for event in Event.objects.all():
            with self.subTest(rule=event.recurrence_rule):
                walked = parse(event.recurrence_rule, event.start) is not None
                self.assertEqual(event.is_recurring, walked)
                self.assertEqual(event.recurrence_until is not None, walked)
