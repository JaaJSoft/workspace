"""Let ``Person.search_text`` hold the whole contact, and rebuild the cut ones.

The column stopped at 1024 characters, so an email past them was not found
and the contact carrying it was created a second time.
"""

import unicodedata
from itertools import batched

from django.db import migrations, models
from django.db.models.functions import Left, Length

# Where the column cut the text until this migration.
FORMER_MAX_LENGTH = 1024


# Frozen copies of common.text.fold_text and people.models.search_text_for as
# of this migration: a later change to either must not rewrite what it did.
def _fold(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _search_text(person):
    parts = [
        person.display_name,
        person.given_name,
        person.family_name,
        person.organization,
        *(entry.get("value", "") for entry in person.emails or []),
        *(entry.get("value", "") for entry in person.phones or []),
    ]
    return _fold(" ".join(part.strip() for part in parts if part and part.strip()))


def _long_texts(apps, schema_editor):
    Person = apps.get_model("people", "Person")
    return (
        Person.objects.using(schema_editor.connection.alias)
        .annotate(text_length=Length("search_text"))
        .filter(text_length__gte=FORMER_MAX_LENGTH)
    )


def rebuild_cut_texts(apps, schema_editor):
    Person = apps.get_model("people", "Person")
    db = schema_editor.connection.alias
    # Listed first: rebuilding a row leaves it among the long ones.
    uuids = list(_long_texts(apps, schema_editor).values_list("uuid", flat=True))
    for batch in batched(uuids, 500, strict=False):
        persons = list(
            Person.objects.using(db)
            .filter(uuid__in=batch)
            .only(
                "display_name",
                "given_name",
                "family_name",
                "organization",
                "emails",
                "phones",
            )
        )
        for person in persons:
            person.search_text = _search_text(person)
        Person.objects.using(db).bulk_update(persons, ["search_text"])


def cut_texts(apps, schema_editor):
    _long_texts(apps, schema_editor).update(
        search_text=Left("search_text", FORMER_MAX_LENGTH)
    )


class Migration(migrations.Migration):
    dependencies = [
        ("people", "0005_person_sort_key"),
    ]

    operations = [
        migrations.AlterField(
            model_name="person",
            name="search_text",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.RunPython(rebuild_cut_texts, cut_texts),
    ]
