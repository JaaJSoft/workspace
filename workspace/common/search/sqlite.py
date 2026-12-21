import re

from django.db.models import BooleanField, FloatField, Value
from django.db.models.expressions import RawSQL

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def to_fts5_match(query):
    """Turn arbitrary user text into a safe FTS5 MATCH expression.

    Each word is wrapped in double quotes so FTS5 treats it as a literal
    string (implicit AND between them). This neutralizes FTS5 operators
    ("-", "*", quotes, NEAR) that would otherwise raise 'fts5: syntax error'.
    """
    tokens = _WORD_RE.findall(query or "")
    return " ".join(f'"{t}"' for t in tokens)


class SqliteFtsFulltext:
    """Matches against an external-content FTS5 table kept in sync by triggers."""

    def apply(self, qs, query, *, sqlite_fts_table, sqlite_rowid_expr, **_):
        match = to_fts5_match(query)
        if not match:
            return qs.none().annotate(search_rank=Value(0.0, output_field=FloatField()))

        # Two reads of the index, each made once for the whole query. The filter
        # takes the matching keys alone, a set SQLite can start from: a search
        # then costs what its words match, not what the queryset holds. The
        # rank looks each row left up in the scored matches.
        # MATERIALIZED, or SQLite inlines the CTE into a MATCH per row, which
        # reopens the index and re-reads every term's whole doclist each time.
        # Both stay inside the caller's queryset, so its filters (access
        # control included) apply in the same SQL, with no cap dropping a
        # caller's rows. -rank flips bm25 (lower = better). A NULL key, a row
        # never indexed, is in no set.
        # Table and key are trusted constants from the index declaration.
        table = f'"{sqlite_fts_table}"'
        hits = f'"{sqlite_fts_table}_hits"'
        return qs.annotate(
            search_rank=RawSQL(
                f"(WITH {hits} AS MATERIALIZED ("
                f"SELECT rowid AS hit, -rank AS score FROM {table} "
                f"WHERE {table} MATCH %s) "
                f"SELECT score FROM {hits} WHERE hit = {sqlite_rowid_expr})",
                (match,),
                output_field=FloatField(),
            )
        ).filter(
            RawSQL(
                f"{sqlite_rowid_expr} IN "
                f"(SELECT rowid FROM {table} WHERE {table} MATCH %s)",
                (match,),
                output_field=BooleanField(),
            )
        )
