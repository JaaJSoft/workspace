import re

from django.db.models import FloatField, Value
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

        # One MATCH for the whole query, materialized, then one lookup per row:
        # a MATCH per row (by rowid) reopens the index each time, and bm25
        # re-reads every term's whole doclist on each opening - seconds on a
        # few thousand rows. Without MATERIALIZED, SQLite inlines the CTE back
        # into that shape. It stays inside the caller's queryset, so its
        # filters (access control included) apply in the same SQL, with no cap
        # dropping a caller's rows. -rank flips bm25 (lower = better); no hit,
        # or a NULL key (a row never indexed), gives NULL, filtered out below.
        # Table and key are trusted constants from the index declaration.
        hits = f'"{sqlite_fts_table}_hits"'
        return qs.annotate(
            search_rank=RawSQL(
                f"(WITH {hits} AS MATERIALIZED ("
                f'SELECT rowid AS hit, -rank AS score FROM "{sqlite_fts_table}" '
                f'WHERE "{sqlite_fts_table}" MATCH %s) '
                f"SELECT score FROM {hits} WHERE hit = {sqlite_rowid_expr})",
                (match,),
                output_field=FloatField(),
            )
        ).filter(search_rank__isnull=False)
