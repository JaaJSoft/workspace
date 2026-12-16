from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("photos", "0031_copy_mediaitem_trees"),
    ]

    operations = [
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
