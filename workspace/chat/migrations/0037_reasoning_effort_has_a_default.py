"""Drop the "auto" reasoning effort nobody is known to have picked.

"auto" was the default, and the page stores every preference whenever one
changes: the value says that somebody once chose compact messages as much as
that they wanted the model to decide. Without it they get the new default.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    UserSetting = apps.get_model("users", "UserSetting")
    db = schema_editor.connection.alias
    for setting in UserSetting.objects.using(db).filter(
        module="chat", key="preferences"
    ):
        value = setting.value
        if isinstance(value, dict) and value.get("reasoningEffort") == "auto":
            del value["reasoningEffort"]
            setting.save(update_fields=["value"])


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0036_conversation_is_temporary"),
        ("users", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
