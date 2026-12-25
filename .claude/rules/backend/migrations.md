---
paths:
  - "workspace/*/models.py"
  - "workspace/*/migrations/**"
  - "workspace/core/tests/test_{migration_db_alias,redundant_indexes}.py"
---

# Migrations and indexes

## Data migrations - always query the connection being migrated

A `RunPython` callable receives a `schema_editor`, but the ORM never reads it. A bare `Model.objects` goes to the **default** database, which is the right one only while there is a single database. `migrate_to_postgres` migrates a PostgreSQL target while SQLite stays the default, and there an unrouted migration silently reads and writes the source instead of the target.

Take the alias from the schema editor and pass it to every manager:

```python
def forwards(apps, schema_editor):
    Event = apps.get_model("calendar", "Event")
    db = schema_editor.connection.alias
    for event in Event.objects.using(db).filter(...).iterator():
        ...
    Event.objects.using(db).bulk_update(batch, ["field"])
```

**When the work lives in a helper, give the helper a `using` parameter** rather than letting it default. Several migrations hand historical models to a service function (`chat.services.threads.backfill_threads`, `chat.services.deletion.purge_deleted_message_backlog`); the connection is the same kind of argument as the models, and a default keeps existing callers working:

```python
def backfill_threads(message_model, participant_model, member_model, using=DEFAULT_DB_ALIAS):
    message_model.objects.using(using).filter(...)
```

**Rules:**

- Route **every** manager access, including a queryset built only to be wrapped in `Subquery()` or `Exists()`. Routing a correlated subquery is a no-op (it compiles against the outer query's connection), but one uniform rule beats reasoning case by case about which accesses matter.
- Never name a database with a literal. `.using("default")` routes every manager and still points at whichever database the migration was not asked to touch.
- Instance `save()` and `delete()` need nothing extra: they inherit `_state.db` from the queryset that loaded the object, so they follow automatically once that queryset is routed.
- A migration is a historical record. Do not import live application code that could change meaning under it - inline the logic instead. The exceptions above pass their models in precisely so the function keeps working against historical model classes.
- `core/tests/test_migration_db_alias.py` enforces all of this mechanically. It exists because the mistake is invisible to the rest of the suite: under a single database `.using(default)` **is** the default, so correct and incorrect code behave identically and no test can tell them apart. Only the SQLite-to-PostgreSQL path in the Docker workflow exercises the difference.

## Indexes - one that starts another is a copy to write, not always one to drop

A foreign key brings its own index, and an index on `(file, -created_at)` starts with the same column: every insert then writes both, about one page of WAL each. When a new index starts with a foreign key's column, the foreign key takes `db_index=False`. A `models.Index` on that column alone is the same index a second time: leave it out. `core/tests/test_redundant_indexes.py` fails on an index that is the start of another one and is not on its lists, and on a foreign key without an index that nothing else serves.

Dropping one that has been there is another matter, because on SQLite `(a)` is more than the start of `(a, b)`. Every index ends with the rowid, so it is really `(a, rowid)`:

- A full-text search in one conversation, folder or account looks each match up by `a=? AND rowid=?`. Only the narrow index can: without it the search reads the whole folder (3,000 steps became 518,000).
- It reads the rows in the order the table stores them. `(a, b)` does too when `b` grows with the insertions (`created_at`), and jumps around the table when it does not (`size`, `updated_at`): the same plan, the same steps, four times the pages.

**Rules:**

- Compare the plans **and the pages read**, on a large database, with the statistics of `ANALYZE` and without: SQLite chooses differently in each. The queries the tests make are not enough, combine the filters of the lists that read the table.
- Drop the index alone: `RunSQL("DROP INDEX ...")` in a `SeparateDatabaseAndState` whose state operation is the `AlterField` (`files/migrations/0087_drop_fileevent_file_index.py`). A plain `AlterField` has SQLite rebuild the table, which takes its full-text triggers away, and PostgreSQL create the foreign key again.
