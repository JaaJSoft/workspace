"""Give the default Notes, Journal and photo import folders a real colour.

They were created with a bare token ("primary") where a folder's colour is the
class its icon is drawn with ("text-primary"), so the icon had no tint at all.
"""

from django.db import migrations

CLASS_OF_TOKEN = {"primary": "text-primary", "success": "text-success"}


def tokens_to_classes(apps, schema_editor):
    File = apps.get_model("files", "File")
    db = schema_editor.connection.alias
    for token, css_class in CLASS_OF_TOKEN.items():
        File.objects.using(db).filter(node_type="folder", color=token).update(
            color=css_class
        )


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0091_retype_markdown_read_as_code"),
    ]

    operations = [
        migrations.RunPython(tokens_to_classes, migrations.RunPython.noop),
    ]
