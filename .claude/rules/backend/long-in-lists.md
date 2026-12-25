---
paths:
  - "workspace/common/{in_lists,bulk_update}.py"
  - "workspace/common/tests/{test_in_lists,test_bulk_update,parameter_limit}.py"
---

# Long lists in a query

## Long `__in` lists - any size, nothing to do at the call site

`field__in=values` binds one parameter per value, and SQLite refuses a statement carrying more than its build allows: 32766 by default (the SQLite a `uv`-managed Python embeds, the image's included), 250000 with Debian's library. A list sized by the data - every message of a folder, every file of a tree, every recipient of a fan-out - gets there on a large account and nowhere else, so no test and no manual check sees it. Mail sync shipped it: a folder past that size failed its flag reconcile on every pass.

`workspace/common/in_lists.py` gives Django's own `In` lookup a form of its own on each database, bound once when `common` loads. A long list goes to the database as **one** parameter and takes the same indexes as the placeholders it replaces: a JSON array SQLite reads back with `json_each`, an array PostgreSQL compares with `= ANY`. It applies to every `__in` there is: filters, excludes, updates, related fields, `prefetch_related`, the admin, third-party apps. PostgreSQL has no limit to stay under while Django inlines its parameters (client-side binding, the default this project keeps); there the array is about cost, one array being cheaper for the driver to format and for the server to plan than thousands of placeholders (15 to 35% off a 30000-value query).

```python
MailMessage.objects.filter(folder=folder, imap_uid__in=uids).update(is_read=True)   # any number of uids
```

**Rules:**

- Write `__in` and pass the whole list. Never cut a list with `itertools.batched` to keep it under the limit: the result stays one queryset to order, count, update or delete, where batches have to be merged by hand. Batching remains right when the work itself is what must be cut - an IMAP command, a blob operation per item, rows loaded into memory, a transaction to keep short.
- On SQLite it takes over a list of text or integer values on one column, longer than 1/64 of the connection's limit. UUIDs, dates and datetimes are text there, so they are covered. Floats, booleans, binary values, a composite key and a list holding expressions keep one placeholder per value, and the limit with them.
- On PostgreSQL it takes over a list of more than 1023 integers or UUIDs, or of text for a text column. An array is typed by its elements where a lone placeholder takes the column's type, so text for any other column (`inet`, a date) keeps its placeholders, as do a list holding an integer past the size of its column and every other value type.
- It covers `__in` and nothing else. A statement that grows with its input another way still meets a limit: a raw query with one placeholder per value, and above all a chain of `Q(...) | Q(...)` built in a loop, which SQLite refuses past **1000** terms (`Expression tree is too large`), long before the parameter limit. To match rows on two columns at once, narrow by each column with its own `__in` and pair the results in Python (`photos/services/album_revocation.py::_made_by`); its regression test lowers that limit with `sqlite_expression_depth(n)`, next to `sqlite_parameter_limit`. `bulk_update` is the one other case handled centrally, see below.
- The regression test of such a path lowers the limit rather than creating 32766 rows: `sqlite_parameter_limit(n)` from `workspace/common/tests/parameter_limit.py`, wrapped around the call under test only.
- It leans on two internals of Django's lookup (`rhs_is_direct_value`, `batch_process_rhs`). `common/tests/test_in_lists.py` fails if a Django upgrade moves them; fix `in_lists.py` then, never the call sites.

**`bulk_update` is rewritten once, never pass a `batch_size` for the limit or for speed.** `workspace/common/bulk_update.py` wraps `QuerySet.bulk_update`, and every caller keeps writing `bulk_update`. Plain values go out as one `UPDATE ... FROM (VALUES ...)` through `django-fast-update`: a single pass over the rows, where Django writes a `CASE` holding one `WHEN` per object and per field, whose cost is the square of the batch. 12000 rows on three fields take 0.2 s instead of 3.5 s on SQLite, 0.6 s instead of 4.2 s on PostgreSQL. What that form cannot express stays with Django's own - a value that is an expression (`F()`), an object listed twice, a model spread over several tables, a queryset that is filtered or sliced - and there the wrapper sizes the batches: 500 objects per statement unless the caller names a `batch_size`, and never more than the statement really binds. Django sizes them wrong twice: as wide as the database allows, which on PostgreSQL is every object in one statement (four minutes for those 12000 rows), and as if an object bound one parameter per field plus two where it binds two per field plus one, which overran SQLite's limit from 6553 objects on three fields. `common/tests/test_bulk_update.py` holds a test that fails the day Django counts its parameters right.
