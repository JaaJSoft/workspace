"""Occurrences that were given the rule of their series lose it.

Changing the same occurrence twice wrote the series' rule on its row. No
listing shows a row that is both a series and the occurrence of another one.
"""

from django.db import migrations
from django.db.models import Q


def forwards(apps, schema_editor):
    Event = apps.get_model("calendar", "Event")
    db = schema_editor.connection.alias
    Event.objects.using(db).filter(
        ~Q(recurrence_rule="") | Q(is_recurring=True),
        recurrence_parent__isnull=False,
    ).update(recurrence_rule="", is_recurring=False, recurrence_until=None)


class Migration(migrations.Migration):
    dependencies = [
        ("calendar", "0028_external_calendar_last_digest"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
