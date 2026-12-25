"""Store what the contact list is ordered by, for the database to page it."""

import unicodedata
from itertools import batched

from django.db import migrations, models


# A frozen copy of people.models.sort_key_for as of this migration: a later
# change to it must not rewrite what this one did.
def _sort_key(display_name):
    first = unicodedata.normalize("NFKD", display_name[:1])[:1].upper()
    initial = first if first.isalpha() else "#"
    rank = "1" if initial == "#" else "0"
    return f"{rank}{initial}\0{display_name.casefold()}".encode()


def fill_sort_keys(apps, schema_editor):
    Person = apps.get_model("people", "Person")
    db = schema_editor.connection.alias
    persons = Person.objects.using(db).only("display_name").iterator(chunk_size=500)
    for batch in batched(persons, 500, strict=False):
        for person in batch:
            person.sort_key = _sort_key(person.display_name)
        Person.objects.using(db).bulk_update(batch, ["sort_key"])


class Migration(migrations.Migration):
    dependencies = [
        ("people", "0004_carddav"),
    ]

    operations = [
        migrations.AddField(
            model_name="person",
            name="sort_key",
            field=models.BinaryField(default=b""),
        ),
        migrations.RunPython(fill_sort_keys, migrations.RunPython.noop),
    ]
