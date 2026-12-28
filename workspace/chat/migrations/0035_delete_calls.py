from django.db import migrations


class Migration(migrations.Migration):
    # Apart from the writes of 0034: PostgreSQL refuses to drop a table in the
    # transaction that wrote rows it refers to.
    dependencies = [
        ("chat", "0034_calls_leave_the_chat"),
    ]

    operations = [
        migrations.DeleteModel(name="CallParticipant"),
        migrations.DeleteModel(name="CallSession"),
    ]
