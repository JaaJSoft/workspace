"""Give every MediaItem row the tree of its file.

A migration of its own, between the one that adds the columns and the one
that indexes them: PostgreSQL refuses to alter a table whose rows the same
transaction has just written.
"""

from django.db import migrations
from django.db.models import OuterRef, Subquery


def copy_trees(apps, schema_editor):
    MediaItem = apps.get_model("photos", "MediaItem")
    File = apps.get_model("files", "File")
    db = schema_editor.connection.alias
    file = File.objects.using(db).filter(pk=OuterRef("file_id"))
    MediaItem.objects.using(db).update(
        owner_id=Subquery(file.values("owner_id")[:1]),
        group_id=Subquery(file.values("group_id")[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("photos", "0030_mediaitem_tree"),
    ]

    operations = [
        migrations.RunPython(copy_trees, migrations.RunPython.noop),
    ]
