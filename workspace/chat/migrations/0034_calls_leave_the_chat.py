"""Hand over what the chat kept of the calls to the ``calls`` module.

A call is a row of that module from now on, and one that was under way when
the instance was upgraded is over: nothing would ever end the line its
conversation keeps of it, which would read "Call started" for good. How long
it lasted is unknown, so the line does not say.

The switch of the call sounds goes along: ``call_sounds`` of the chat becomes
``sounds`` of the calls.
"""

from django.db import migrations


def end_calls_under_way(apps, schema_editor):
    Message = apps.get_model("chat", "Message")
    db = schema_editor.connection.alias
    lines = list(Message.objects.using(db).filter(call_session__state="active"))
    for line in lines:
        line.tool_data = {**(line.tool_data or {}), "state": "ended"}
        line.body = "Call ended"
    Message.objects.using(db).bulk_update(lines, ["tool_data", "body"])


def move_sounds(apps, schema_editor):
    UserSetting = apps.get_model("users", "UserSetting")
    UserSetting.objects.using(schema_editor.connection.alias).filter(
        module="chat", key="call_sounds"
    ).update(module="calls", key="sounds")


def move_sounds_back(apps, schema_editor):
    UserSetting = apps.get_model("users", "UserSetting")
    UserSetting.objects.using(schema_editor.connection.alias).filter(
        module="calls", key="sounds"
    ).update(module="chat", key="call_sounds")


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0033_message_search_splits_punctuation"),
        ("users", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(end_calls_under_way, migrations.RunPython.noop),
        migrations.RunPython(move_sounds, move_sounds_back),
    ]
