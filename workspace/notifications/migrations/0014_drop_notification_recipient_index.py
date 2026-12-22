"""Drop the index of ``Notification.recipient`` alone, the start of the one on
``(recipient, -created_at)``.

The database only loses the index: an ``AlterField`` would have SQLite rebuild
the table, and PostgreSQL drop the foreign key to create it again.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0013_notification_album"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "DROP INDEX IF EXISTS "
                        '"notifications_notification_recipient_id_d055f3f0"'
                    ),
                    reverse_sql=(
                        "CREATE INDEX "
                        '"notifications_notification_recipient_id_d055f3f0" '
                        'ON "notifications_notification" ("recipient_id")'
                    ),
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="notification",
                    name="recipient",
                    field=models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notifications",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
    ]
