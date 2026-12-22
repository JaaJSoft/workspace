"""Drop the index of ``FileEvent.file`` alone, the start of
``file_event_file_created``.

The database only loses the index: an ``AlterField`` would have SQLite rebuild
the table, and PostgreSQL drop the foreign key to create it again.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0086_storage_usage_warned_level"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql='DROP INDEX IF EXISTS "files_fileevent_file_id_8f52e96c"',
                    reverse_sql=(
                        'CREATE INDEX "files_fileevent_file_id_8f52e96c" '
                        'ON "files_fileevent" ("file_id")'
                    ),
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="fileevent",
                    name="file",
                    field=models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="files.file",
                    ),
                ),
            ],
        ),
    ]
