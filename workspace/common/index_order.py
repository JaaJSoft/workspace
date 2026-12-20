"""A read that an index serves in order, kept in that order on SQLite
before 3.47.

SQLite plans a query that has an ORDER BY twice: once to estimate how many
rows come out, once more with that estimate to weigh a sort. Before 3.47 the
second pass was handed the estimate plus one, and read a zero as "no estimate
yet, leave the ORDER BY out". At the one estimate that gives it, a notch under
one row, the order an index reads in is forgotten and a sort is put on top of
the plan.

On one table that costs little: with a LIMIT, SQLite still reads in the
index's order and stops early. Through a join it does so only when the
ordered table is the last one read. A page read from an index and joined by
key to its rows is not: the index is read from its far end, all of it, and
sorted to keep the first rows.

Every condition of a WHERE clause moves the estimate by a notch, and so do
the statistics of the tables, so which queries land on that value cannot be
told ahead. ``in_index_order`` takes a query out of its reach instead, with a
condition that is always true and that the planner is told never is
(``likelihood(..., 0.0)``): the estimate ends far below, whatever the rest of
the query does to it.

Only SQLite before 3.47 is sent it. Any other database, and a SQLite that
plans the ORDER BY at every estimate, gets the query as it was.
"""

from django.core.exceptions import FullResultSet
from django.db.models import F
from django.db.models.constants import LOOKUP_SEP
from django.db.models.lookups import Exact
from django.db.models.sql.constants import LOUTER

# The first SQLite whose planner keeps the ORDER BY at every estimate.
ORDER_KEPT_FROM = (3, 47, 0)


class _NeverByTheEstimate(Exact):
    """``column = column``, counted by SQLite's planner as never true.

    Not ``column IS NOT NULL``: on a column that cannot be null SQLite folds
    it into a constant, which weighs nothing in the estimate. A lookup, the
    one kind of condition Django writes into a WHERE clause as it is:
    compared to a boolean, SQLite would not read the likelihood off it.
    """

    def __init__(self, column):
        self.column = column
        super().__init__(F(column), F(column))

    def resolve_expression(self, query=None, *args, **kwargs):
        resolved = super().resolve_expression(query, *args, **kwargs)
        found = resolved.lhs
        if found.target.null:
            # Null on a row, the condition would leave the row out.
            raise ValueError(f"{self.column!r} can be null")
        if LOOKUP_SEP in self.column and found.alias == query.get_initial_alias():
            # Django reads the key of a row a foreign key points to off the
            # foreign key itself, which is the queryset's own table.
            raise ValueError(f"{self.column!r} is not read from the related table")
        if query.alias_map[found.alias].join_type == LOUTER:
            # Null too where the other side has no row: the row would go on
            # the one database that is sent the condition.
            raise ValueError(f"{self.column!r} is read through an outer join")
        return resolved

    def as_sql(self, compiler, connection):
        raise FullResultSet

    def as_sqlite(self, compiler, connection):
        if connection.Database.sqlite_version_info >= ORDER_KEPT_FROM:
            raise FullResultSet
        sql, params = super().as_sql(compiler, connection)
        return f"likelihood({sql}, 0.0)", params


def in_index_order(queryset, column="pk"):
    """*queryset*, for a page read from an index in the order it is asked
    in: SQLite before 3.47 then keeps to that order whatever it estimates
    (see the module's docstring). The rows are the same.

    *column* names a column of the table that index is on, one that is never
    null: its key, reached through a relation when the table is not the
    queryset's own (``"media_item__pk"``). The queryset must already keep to
    the rows that have one there (an inner join), or the condition would
    leave the others out. The planner takes that table to give next to no
    row, which also makes reading it first look best: named on a table the
    page looks up by key instead, that one would be read first, all of it.

    For a listing whose index holds the whole order and whose every page
    would otherwise cost the rows before it. A query that sorts anyway gains
    nothing from it.
    """
    return queryset.filter(_NeverByTheEstimate(column))
