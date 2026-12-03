"""Add ``File.sort_name`` and fill it from every row's name."""

import unicodedata
from itertools import batched

from django.db import migrations

import workspace.files.models

BATCH = 1000
MAX_LENGTH = 1024


def fold_text(text):
    """Inlined from ``common.text``: a migration does not import live code."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def fill_sort_names(apps, schema_editor):
    File = apps.get_model("files", "File")
    db = schema_editor.connection.alias
    rows = File.objects.using(db).order_by("pk").only("pk", "name")
    last = None
    while True:
        page = rows if last is None else rows.filter(pk__gt=last)
        chunk = list(page[:BATCH])
        if not chunk:
            return
        for row in chunk:
            row.sort_name = fold_text(row.name)[:MAX_LENGTH]
        for batch in batched(chunk, 500, strict=False):
            File.objects.using(db).bulk_update(batch, ["sort_name"])
        last = chunk[-1].pk


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0081_file_usage_indexes_key_on_size"),
    ]

    operations = [
        migrations.AddField(
            model_name="file",
            name="sort_name",
            field=workspace.files.models.FoldedKeyField(
                default="", max_length=1024, source="name"
            ),
            preserve_default=False,
        ),
        migrations.RunPython(fill_sort_names, migrations.RunPython.noop),
    ]
