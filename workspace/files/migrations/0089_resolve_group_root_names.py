"""Give every group's root folder a name of its own.

Two groups could name their root folder the same, and on a disk both trees
were then written into one directory of ``files/groups``. The next migration
makes the name unique across groups, and cannot be applied while two live
root folders hold one.

One folder of each clash keeps the name: the one whose group is called that
way, or else the oldest. The others take the name of their own group, as a
folder created from the interface does, or ``name (Copy N)`` when that is not
free. Their bytes follow them, with the helpers of
``0063_resolve_duplicate_names``: each blob moves with the row that names it,
so what the other group keeps in the shared directory stays there. Not
atomic, for the same reason.
"""

import importlib
import unicodedata

from django.db import migrations
from django.db.models import Count

resolve_0063 = importlib.import_module(
    "workspace.files.migrations.0063_resolve_duplicate_names"
)
resolve_0066 = importlib.import_module(
    "workspace.files.migrations.0066_resolve_caseless_names"
)
sort_names_0082 = importlib.import_module(
    "workspace.files.migrations.0082_file_sort_name"
)
caseless = resolve_0066.caseless


def free_name(row, taken):
    group_name = unicodedata.normalize("NFC", row.group.name)
    is_valid = (
        group_name not in ("", ".", "..")
        and "/" not in group_name
        and "\\" not in group_name
    )
    if is_valid and caseless(group_name) not in taken:
        return group_name
    return resolve_0066.copy_name(row.name, row.node_type, taken)


def resolve_group_root_names(apps, schema_editor):
    File = apps.get_model("files", "File")
    db = schema_editor.connection.alias
    storage = File._meta.get_field("content").storage

    roots = File.objects.using(db).filter(
        group__isnull=False, parent__isnull=True, deleted_at__isnull=True
    )
    clashes = (
        roots.values("name_key").annotate(n=Count("pk")).filter(n__gt=1).order_by()
    )
    taken = set(roots.values_list("name_key", flat=True))
    for clash in list(clashes):
        holders = list(
            roots.filter(name_key=clash["name_key"])
            .select_related("owner", "group")
            .order_by("created_at", "pk")
        )
        holders.sort(key=lambda row: caseless(row.group.name) != row.name_key)
        keeper = holders[0]
        for row in holders[1:]:
            new_name = free_name(row, taken)
            taken.add(caseless(new_name))
            resolve_0063._rename(File, db, storage, row, new_name, keeper)
            File.objects.using(db).filter(pk=row.pk).update(
                name_key=caseless(new_name),
                sort_name=sort_names_0082.fold_text(new_name)[
                    : sort_names_0082.MAX_LENGTH
                ],
            )


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("files", "0088_drop_repeated_indexes"),
    ]

    operations = [
        migrations.RunPython(resolve_group_root_names, migrations.RunPython.noop),
    ]
