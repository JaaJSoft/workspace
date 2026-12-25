---
paths:
  - "workspace/{files,photos}/{queries,search,filters}.py"
  - "workspace/{files,photos}/services/**"
  - "workspace/{files,photos}/views/**"
  - "workspace/{files,photos}/ui/views.py"
  - "workspace/files/tests/plans.py"
  - "workspace/*/tests/test_*plans.py"
---

# Queries on File

## The trash column - a query on `File` starts from the user's rows, never from `deleted_at`

Nearly every row of `files_file` is out of the trash, so `deleted_at IS NULL` narrows nothing, but SQLite does not know that. Without statistics on the table (`sqlite_stat1`, written by `ANALYZE` - the maintenance pass runs a plain `PRAGMA optimize`, which only analyzes the tables its own connection used), the planner takes the condition for the most selective one and starts the query from the single-column `deleted_at` index. With statistics it may scan the table instead. Either way the query reads every live file of the instance, every user's, to keep the few it was about. Its cost follows the size of the instance, not the user's data, so a dev database and the whole test suite never show it. The photos sidebar shipped it on every page: 2 s on an instance of 365k files, 0.18 s once fixed. `accessible_file_ids`, `_live_among`, `photos.queries._opened` and the files graph had each been rewritten for it before.

The trap is a query that reads `File`, directly or through a subquery, and tests `deleted_at` next to conditions SQLite cannot rate as narrower: a `pk__in` list or subquery, a join from another table (`file__deleted_at__isnull=True`), a `file_id__in=` a queryset of files. A filter that pairs `deleted_at` with the user on a composite index (`owner`/`deleted_at`, `group`/`deleted_at`) is safe: that is what those indexes are for.

```python
# ❌ plans from the deleted_at index: every live file, to find the few named
File.objects.filter(pk__in=shares.values("file_id"), deleted_at__isnull=True)
AlbumItem.objects.filter(file_id__in=live_media, album__in=albums)

# ✅ driven from the user's rows, each file looked up by its key
AlbumItem.objects.filter(Exists(live_media.filter(pk=OuterRef("file_id"))), album__in=albums)
File.objects.filter(pk__in=_live_shares(shares).values("file_id"))
```

**Rules:**

- Start from what is the user's - their shares, albums, groups, tree - and reach the files by key: a correlated `Exists(files.filter(pk=OuterRef("file_id")))`, or one question per row with `OuterRef("pk")` (`photos.queries.library_groups` asks group by group). Narrowing the list first (`pk__in=` an album's items) does not change the plan.
- Test the trash where it cannot drive the plan: inside each arm of a UNION, next to the owner or the group (`accessible_file_ids(user, include_deleted=False)`, never `deleted_at__isnull=True` on the outer query); through an expression on rows read from another table (`files.queries._live_shares`); in Python on rows a request named by key (`_live_among`, `photos.queries._opened`).
- A full-text search starts from its matches, and any equality on an indexed column of the searched table (`mime_type`, the owner, `deleted_at`) looks like a better start to SQLite without statistics. Those conditions go inside `reachable_hits(user, **narrowed)` or `library_hits(user)`, which ask them of each match by its key, never on the queryset handed to `apply_fulltext`; the parent of a hit is prefetched, not joined. `core/tests/test_search_plans.py` reads the plan of every provider of the palette.
- Reach for the access helpers first (`shared_files_qs`, `accessible_file_ids`, `user_files_qs`, `user_group_files_qs`): they already avoid it.
- A query that reads files is tested on its plan, not on a query count or a timing. `instance_walks(run)` from `workspace/files/tests/plans.py` runs the call, explains every `SELECT` it made and returns the steps that scan `files_file` or read it from the `deleted_at` index: assert it returns nothing. Keep a control test next to it that runs the old shape and sees the walk, so the assertion is known to bite (`photos/tests/test_library_plans.py`, `files/tests/test_request_cost.py::SharedFilesPlanTests`). The test database has no statistics, which is the case that breaks.
