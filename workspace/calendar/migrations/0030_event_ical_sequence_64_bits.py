"""``Event.ical_sequence`` holds 64 bits: some senders number the revisions of
an event with a timestamp in milliseconds.

Only PostgreSQL has anything to change. An integer column of SQLite holds 64
bits already, and an ``AlterField`` would have it rebuild the table, which
takes its full-text triggers away.
"""

from django.db import migrations, models


def _set_type(column_type):
    def alter(apps, schema_editor):
        if schema_editor.connection.vendor == "postgresql":
            schema_editor.execute(
                "ALTER TABLE calendar_event "
                f"ALTER COLUMN ical_sequence TYPE {column_type}"
            )

    return alter


class Migration(migrations.Migration):
    dependencies = [
        ("calendar", "0029_occurrences_have_no_rule"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(_set_type("bigint"), _set_type("integer")),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="event",
                    name="ical_sequence",
                    field=models.BigIntegerField(default=0),
                ),
            ],
        ),
    ]
