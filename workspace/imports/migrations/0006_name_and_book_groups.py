from django.db import migrations

_GROUP_PREFIX = "group:"


def _group_of(target):
    """The group a stored target word names; None for one's own address book."""
    if isinstance(target, str) and target.startswith(_GROUP_PREFIX):
        group_id = target[len(_GROUP_PREFIX) :]
        if group_id.isdigit():
            return int(group_id)
    return None


def _word_of(group):
    return "mine" if group is None else f"{_GROUP_PREFIX}{group}"


def _rewrite(apps, schema_editor, convert):
    ImportJob = apps.get_model("imports", "ImportJob")
    db = schema_editor.connection.alias
    changed = []
    for job in ImportJob.objects.using(db).only("uuid", "options").iterator():
        contacts = (job.options or {}).get("contacts")
        books = contacts.get("books") if isinstance(contacts, dict) else None
        if not isinstance(books, list):
            continue
        contacts["books"] = [convert(book) for book in books]
        changed.append(job)
    ImportJob.objects.using(db).bulk_update(changed, ["options"])


def name_books_by_group(apps, schema_editor):
    """An address book to import was stored as ``{"id", "target"}``, the
    target being the word ``mine`` or ``group:<id>``. It is now
    ``{"remote_id", "group"}``. Earlier jobs are rewritten too: an import run
    again only skips what a job with the same options already brought over."""

    def convert(book):
        if not isinstance(book, dict) or "remote_id" in book:
            return book
        return {"remote_id": book.get("id"), "group": _group_of(book.get("target"))}

    _rewrite(apps, schema_editor, convert)


def name_books_by_target(apps, schema_editor):
    def convert(book):
        if not isinstance(book, dict) or "remote_id" not in book:
            return book
        return {"id": book["remote_id"], "target": _word_of(book.get("group"))}

    _rewrite(apps, schema_editor, convert)


class Migration(migrations.Migration):
    dependencies = [
        ("imports", "0005_login_flow"),
    ]

    operations = [
        migrations.RenameField(
            model_name="importconnection", old_name="label", new_name="name"
        ),
        migrations.RenameField(
            model_name="importloginflow", old_name="label", new_name="name"
        ),
        migrations.RunPython(name_books_by_group, name_books_by_target),
    ]
