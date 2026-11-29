from django.db import migrations, models


def to_running(apps, schema_editor):
    """A task at work was `processing`; every long job of the API says `running`."""
    AITask = apps.get_model("ai", "AITask")
    db = schema_editor.connection.alias
    AITask.objects.using(db).filter(status="processing").update(status="running")


def to_processing(apps, schema_editor):
    AITask = apps.get_model("ai", "AITask")
    db = schema_editor.connection.alias
    AITask.objects.using(db).filter(status="running").update(status="processing")


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0026_usermemory_uuid_pk"),
    ]

    operations = [
        migrations.AlterField(
            model_name="aitask",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("running", "Running"),
                    ("completed", "Completed"),
                    ("failed", "Failed"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
        migrations.RunPython(to_running, to_processing),
    ]
