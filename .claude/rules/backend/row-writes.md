---
paths:
  - "workspace/*/services/**"
  - "workspace/*/views.py"
  - "workspace/*/views/**"
  - "workspace/*/tasks.py"
  - "workspace/*/tasks/**"
  - "workspace/*/{queries,search,signals}.py"
  - "workspace/common/folding.py"
  - "workspace/common/tests/row_writes.py"
---

# Row writes and substring search

## Row writes - `save()` writes the columns you changed, never the whole row

`Model.save()` writes **every** column from the instance in memory. A mutation that means to change one field therefore republishes the snapshot it was loaded from, and anything another writer landed on that row in between is silently reverted. The instance is loaded when a request begins and saved when it ends, so the window is the whole request.

```python
file_obj.name = new_name
file_obj.save()                                   # ❌ also rewrites content_hash,
                                                  #    size, locked_by, deleted_at...
file_obj.save(update_fields=["name", "content"])  # ✅ the two columns a rename changes
```

We shipped this twice on the same model. A rename moves the blob and writes the row afterwards, so a save that landed in between kept its bytes on storage while the row went back to the previous version's hash and size - the row describing content it no longer had. The lock was the same story: both pre-write checks passed against the stale snapshot, then the save put `locked_by` back to `NULL`.

**Rules:**

- Any `save()` on a row that already exists names its `update_fields`. A freshly constructed row is exempt - an insert writes every column by definition.
- List the columns the code actually assigned, the ones a helper assigned on its behalf included (`rename` writes `name` **and** `content`, because the storage move repointed `content.name`). `File.save()` adds `path` itself.
- Prefer a queryset `.update()` when nothing needs the instance afterwards, and a **conditional** one whenever the write must not land on a row somebody else moved - see `content_writes._write_content_row`, where the `UPDATE` carrying the lock predicate *is* the content write.
- Never widen an `update_fields` list to "fix" a value that looks stale. A column that belongs to another writer is not yours to publish.

`workspace/common/tests/row_writes.py` enforces this mechanically for `File`, armed for the whole suite by `workspace/test_runner.py`: a bare `save()` from application code fails the test at its own call site. Test code is exempt - a fixture setting `deleted_at` and saving is building state, not racing anybody. It exists because the mistake is invisible otherwise: under a single writer the row ends up identical either way, and only a race tells the two apart.

## Substring search - `__ficontains`, never `__icontains`

A search box that matches a column by substring uses the `ficontains` lookup from `workspace/common/folding.py`, registered on every `CharField` and `TextField`. It folds case and accents on both sides, in the database: `title__ficontains="reunion"` finds "Réunion", and `"élodie"` finds "ÉLODIE". A plain `__icontains` does neither on SQLite (`LIKE` only folds ASCII case) and ignores accents on PostgreSQL, so the same query finds a note through the full-text index and misses the conversation next to it.

```python
qs.filter(Q(title__ficontains=q) | Q(description__ficontains=q))
qs.annotate(folded=Fold("name"))   # the folded value itself, when one is needed
```

- It compiles to `lower(f_unaccent(...))` on PostgreSQL and to a `fold_text` function registered on every SQLite connection. No index serves it - it scans, like the `icontains` it replaces. A hot, short field can keep a folded shadow column instead (`Person.search_text`, folded with `fold_text`).
- Exact matches on identifiers (`username__iexact`, an email, a slug) are not searches: leave them alone.
