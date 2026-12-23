"""Events whose rule is no longer walked become the plain events they now are.

A rule that recurs by the hour or below, or that carries an EXRULE, is not a
series any more. A row still marked as one would show no occurrence at all.
"""

from django.db import migrations

NO_LONGER_WALKED = r"FREQ=(HOURLY|MINUTELY|SECONDLY)|EXRULE"


def forwards(apps, schema_editor):
    Event = apps.get_model("calendar", "Event")
    Event.objects.using(schema_editor.connection.alias).filter(
        is_recurring=True, recurrence_rule__iregex=NO_LONGER_WALKED
    ).update(is_recurring=False, recurrence_until=None)


class Migration(migrations.Migration):
    dependencies = [
        ("calendar", "0026_eventmember_reply_pending_since"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
