import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("photos", "0031_copy_mediaitem_trees"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="mediaitem",
            name="owner",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddIndex(
            model_name="mediaitem",
            index=models.Index(
                condition=models.Q(("group__isnull", True)),
                fields=["owner", "taken_at", "file"],
                name="media_item_personal_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="mediaitem",
            index=models.Index(
                condition=models.Q(("group__isnull", False)),
                fields=["group", "taken_at", "file"],
                name="media_item_group_idx",
            ),
        ),
    ]
