from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

from workspace.common import search as fts
from workspace.common.search.fallback import IcontainsFulltext
from workspace.common.search.postgres import PostgresFulltext
from workspace.common.search.schema import FulltextIndex
from workspace.common.search.sqlite import SqliteFtsFulltext, to_fts5_match

User = get_user_model()

# fts_table derives to auth_user_fts; the SQLite branch tests create that
# exact table so the derived name resolves.
USER_FTS = FulltextIndex(table="auth_user", columns=("first_name", "username"))
USER_NAME_FTS = FulltextIndex(table="auth_user", columns=("first_name",))


class Fts5MatchSanitizerTests(TestCase):
    def test_plain_words_are_quoted_and_anded(self):
        self.assertEqual(to_fts5_match("hello world"), '"hello" "world"')

    def test_stray_operators_are_neutralized(self):
        # A lone quote or dash would raise "fts5: syntax error" if passed raw.
        self.assertEqual(to_fts5_match('quarterly" -report'), '"quarterly" "report"')

    def test_empty_query_yields_empty_string(self):
        self.assertEqual(to_fts5_match("   "), "")

    def test_unicode_word_characters_are_kept(self):
        self.assertEqual(to_fts5_match("café réunion"), '"café" "réunion"')


class Fts5ProbeTests(TestCase):
    def test_probe_failure_is_not_cached(self):
        # A transient error (locked db, dropped connection) must not pin the
        # degraded fallback for the whole process lifetime; only a real
        # probe result may be cached.
        orig_cache = fts._fts5_available_cache
        fts._fts5_available_cache = None
        try:
            with mock.patch("workspace.common.search.connection") as conn:
                conn.cursor.side_effect = RuntimeError("boom")
                self.assertFalse(fts.fts5_available())
            self.assertIsNone(fts._fts5_available_cache)
        finally:
            fts._fts5_available_cache = orig_cache


class PostgresBackendTests(TestCase):
    """The PG backend runs only on PostgreSQL (selected by vendor), so these
    assert on the emitted SQL rather than executing it - inspectable on any
    backend."""

    def test_tsvector_column_is_qualified_by_the_base_table(self):
        # An unqualified `search_tsv` becomes "column reference is ambiguous"
        # the moment the queryset joins a second FTS-indexed table that also
        # carries a search_tsv column (e.g. tasks joined to projects). The
        # column must be qualified with the base model's table.
        qs = PostgresFulltext().apply(User.objects.all(), "ada", pg_column="search_tsv")
        sql = str(qs.query)
        self.assertIn('"auth_user".search_tsv', sql)
        self.assertNotIn("ts_rank(search_tsv", sql)


class FallbackBranchTests(TestCase):
    """When FTS5 is unavailable, apply_fulltext degrades to icontains."""

    @classmethod
    def setUpTestData(cls):
        cls.u1 = User.objects.create_user(
            username="a", email="a@x.io", first_name="Ada"
        )
        cls.u2 = User.objects.create_user(
            username="b", email="b@x.io", first_name="Bob"
        )
        cls.u3 = User.objects.create_user(
            username="c", email="c@x.io", first_name="Élodie"
        )

    def test_fallback_filters_and_annotates_rank(self):
        if connection.vendor != "sqlite":
            self.skipTest("Only SQLite falls back, on a build without FTS5")
        orig = fts.fts5_available
        fts.fts5_available = lambda: False
        try:
            qs = fts.apply_fulltext(User.objects.all(), "ada", index=USER_FTS)
            rows = list(qs.order_by("-search_rank", "username"))
        finally:
            fts.fts5_available = orig
        self.assertEqual([r.username for r in rows], ["a"])
        self.assertEqual(rows[0].search_rank, 0.0)

    def test_fallback_ignores_accents_and_non_ascii_case(self):
        # The full-text indexes it stands in for fold accents; SQLite's LIKE
        # alone folds neither them nor the case of "É".
        qs = IcontainsFulltext().apply(
            User.objects.all(), "elodie", fallback_fields=("first_name",)
        )
        self.assertEqual([r.username for r in qs], ["c"])

    def test_empty_fallback_fields_return_no_rows(self):
        # A FulltextIndex rejects empty columns, but the strategy keeps its
        # own fail-safe: an empty Q() would match every row.
        qs = IcontainsFulltext().apply(User.objects.all(), "ada", fallback_fields=())
        self.assertEqual(list(qs), [])

    def test_blank_query_returns_no_rows_on_fallback(self):
        # An empty query would make icontains="" match every row; a
        # whitespace-only query strips to empty. Both must yield no rows.
        orig = fts.fts5_available
        fts.fts5_available = lambda: False
        try:
            for blank in ("", "   "):
                qs = fts.apply_fulltext(User.objects.all(), blank, index=USER_FTS)
                self.assertEqual(list(qs), [], f"blank query {blank!r} matched rows")
        finally:
            fts.fts5_available = orig


class PostgresFtsBranchTests(TestCase):
    """Exercise the real PostgreSQL branch against a generated tsvector column,
    built from the declaration inside the test's transaction."""

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL required")
        with connection.cursor() as c:
            c.execute(USER_NAME_FTS.pg_forward_sql())

    def _usernames(self, query):
        qs = fts.apply_fulltext(User.objects.all(), query, index=USER_NAME_FTS)
        return {u.username for u in qs}

    def test_a_word_is_found_inside_a_file_name(self):
        # PostgreSQL's parser reads these as one host, file, email or
        # version token each, and never as the words they hold.
        names = {
            "report": "quarterly-report.pdf",
            "beach": "sunset-beach.jpg",
            "img": "IMG_2024.jpg",
            "bob": "bob@example.org",
            "notes": "a/b/notes.txt",
            "14": "v3.14",
        }
        for username, first_name in names.items():
            User.objects.create_user(username=username, first_name=first_name)

        for word in names:
            with self.subTest(word=word):
                self.assertEqual(self._usernames(word), {word})

    def test_the_query_is_cut_like_the_text(self):
        User.objects.create_user(username="pdf", first_name="quarterly-report.pdf")
        User.objects.create_user(username="other", first_name="quarterly figures")

        self.assertEqual(self._usernames("quarterly-report.pdf"), {"pdf"})
        self.assertEqual(self._usernames("report quarterly"), {"pdf"})
        self.assertEqual(self._usernames("REPORT.PDF"), {"pdf"})

    def test_accents_are_ignored(self):
        User.objects.create_user(username="cv", first_name="Résumé.odt")

        self.assertEqual(self._usernames("resume"), {"cv"})

    def test_every_word_must_match_and_none_is_an_operator(self):
        User.objects.create_user(username="both", first_name="red or blue")
        User.objects.create_user(username="red", first_name="red")

        self.assertEqual(self._usernames("red or blue"), {"both"})
        self.assertEqual(self._usernames("red -blue"), {"both"})

    def test_punctuation_alone_matches_nothing(self):
        User.objects.create_user(username="dots", first_name="...")

        self.assertEqual(self._usernames("..."), set())


class SqliteFtsBranchTests(TestCase):
    """Exercise the real SQLite FTS5 branch against an ephemeral FTS table."""

    def setUp(self):
        if connection.vendor != "sqlite" or not fts.fts5_available():
            self.skipTest("SQLite + FTS5 required")
        self.u1 = User.objects.create_user(
            username="alpha", email="a@x.io", first_name="Résumé Writer"
        )
        self.u2 = User.objects.create_user(
            username="beta", email="b@x.io", first_name="Plain Person"
        )
        with connection.cursor() as c:
            c.execute(
                "CREATE VIRTUAL TABLE auth_user_fts USING fts5("
                "first_name, content='auth_user', content_rowid='id', "
                "tokenize='unicode61 remove_diacritics 2')"
            )
            c.execute("INSERT INTO auth_user_fts(auth_user_fts) VALUES('rebuild')")

    def tearDown(self):
        with connection.cursor() as c:
            c.execute("DROP TABLE IF EXISTS auth_user_fts")

    def test_match_is_accent_insensitive_and_ranked(self):
        qs = fts.apply_fulltext(
            User.objects.all(),
            "resume",  # no accent; must still match "Résumé"
            index=USER_NAME_FTS,
        ).order_by("-search_rank")
        rows = list(qs)
        self.assertEqual([r.username for r in rows], ["alpha"])
        self.assertIsInstance(rows[0].search_rank, float)

    def test_queryset_filters_apply_before_any_result_cap(self):
        # SQLite serves small production environments, so a queryset's
        # access-control filters must apply INSIDE the FTS query. A global
        # top-N cap taken before those filters can starve a user out of
        # their own matches when other rows rank higher. The cap is patched
        # tiny (create=True keeps the patch valid once the cap is gone) to
        # reproduce that starvation without thousands of rows.
        for i in range(3):
            User.objects.create_user(
                username=f"noisy{i}",
                email=f"n{i}@x.io",
                first_name="starve starve starve starve",
            )
        target = User.objects.create_user(
            username="target", email="t@x.io", first_name="starve"
        )
        with connection.cursor() as c:
            c.execute("INSERT INTO auth_user_fts(auth_user_fts) VALUES('rebuild')")

        restricted = User.objects.filter(pk=target.pk)
        with mock.patch.object(fts, "_SQLITE_SAFETY_LIMIT", 2, create=True):
            qs = fts.apply_fulltext(restricted, "starve", index=USER_NAME_FTS)
            self.assertEqual([u.username for u in qs], ["target"])

    def test_no_match_returns_empty(self):
        qs = fts.apply_fulltext(User.objects.all(), "zzzznomatch", index=USER_NAME_FTS)
        self.assertEqual(list(qs), [])

    def test_each_row_gets_the_rank_fts5_gives_its_document(self):
        for username, first_name in (
            ("once", "ledger notes"),
            ("twice", "ledger ledger"),
            ("diluted", "ledger and a great many other words besides"),
        ):
            User.objects.create_user(
                username=username, email=f"{username}@x.io", first_name=first_name
            )
        with connection.cursor() as c:
            c.execute("INSERT INTO auth_user_fts(auth_user_fts) VALUES('rebuild')")
            c.execute(
                "SELECT rowid, -rank FROM auth_user_fts WHERE auth_user_fts MATCH %s",
                [to_fts5_match("ledger")],
            )
            expected = dict(c.fetchall())

        rows = fts.apply_fulltext(
            User.objects.all(), "ledger", index=USER_NAME_FTS
        ).order_by("-search_rank")

        self.assertEqual({u.pk: u.search_rank for u in rows}, expected)
        self.assertEqual(
            [u.username for u in rows], ["twice", "once", "diluted"], expected
        )

    def test_the_index_is_read_by_one_match_never_once_per_row(self):
        # FTS5 writes "=" in its index string for a lookup by rowid: one MATCH
        # per row of the queryset, each re-reading every term's whole doclist.
        qs = fts.apply_fulltext(User.objects.all(), "resume", index=USER_NAME_FTS)
        sql, params = qs.query.sql_with_params()
        with connection.cursor() as c:
            c.execute("EXPLAIN QUERY PLAN " + sql, params)
            plan = [row[-1] for row in c.fetchall()]

        reads = [line for line in plan if line.startswith("SCAN auth_user_fts ")]
        self.assertTrue(reads, plan)
        for line in reads:
            self.assertNotIn("=", line.rpartition(":")[2], plan)

    def test_the_matches_are_scored_once(self):
        # Scoring reads the whole doclist of every word: filtering on the rank
        # did it a second time, for the same rows.
        qs = fts.apply_fulltext(User.objects.all(), "resume", index=USER_NAME_FTS)
        sql, params = qs.query.sql_with_params()
        with connection.cursor() as c:
            c.execute("EXPLAIN QUERY PLAN " + sql, params)
            plan = [row[-1] for row in c.fetchall()]

        self.assertEqual(plan.count("MATERIALIZE auth_user_fts_hits"), 1, plan)


class SqliteFtsUnindexedRowTests(TestCase):
    """A row whose FTS key is NULL has never been indexed and matches nothing."""

    # Stands in for a nullable key column that is only assigned once the row
    # is indexed: NULL for inactive users.
    ROWID_EXPR = '(CASE WHEN "auth_user".is_active THEN "auth_user".id END)'

    def setUp(self):
        if connection.vendor != "sqlite" or not fts.fts5_available():
            self.skipTest("SQLite + FTS5 required")
        self.indexed = User.objects.create_user(username="indexed", email="i@x.io")
        self.unindexed = User.objects.create_user(
            username="unindexed", email="u@x.io", is_active=False
        )
        with connection.cursor() as c:
            c.execute("CREATE VIRTUAL TABLE auth_user_fts USING fts5(body, content='')")
            c.execute(
                "INSERT INTO auth_user_fts(rowid, body) VALUES (%s, 'treasurer')",
                [self.indexed.pk],
            )

    def tearDown(self):
        with connection.cursor() as c:
            c.execute("DROP TABLE IF EXISTS auth_user_fts")

    def _search(self, query):
        qs = SqliteFtsFulltext().apply(
            User.objects.all(),
            query,
            sqlite_fts_table="auth_user_fts",
            sqlite_rowid_expr=self.ROWID_EXPR,
        )
        return [u.username for u in qs]

    def test_unindexed_row_does_not_borrow_a_matching_documents_rank(self):
        self.assertEqual(self._search("treasurer"), ["indexed"])


@skipUnless(connection.vendor == "postgresql", "the functions are PostgreSQL's")
class EmptySearchPathTests(TestCase):
    """pg_restore creates the generated search columns with an empty
    search_path: a function that calls another one without naming its schema
    is not found there, and the table is lost."""

    def _call(self, function, value):
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_schema()")
            schema = connection.ops.quote_name(cursor.fetchone()[0])
            cursor.execute("SET LOCAL search_path = ''")
            cursor.execute(f"SELECT {schema}.{function}(%s)", [value])
            return cursor.fetchone()[0]

    def test_f_unaccent_is_self_contained(self):
        self.assertEqual(self._call("f_unaccent", "Résumé"), "Resume")

    def test_f_fts_text_is_self_contained(self):
        self.assertEqual(self._call("f_fts_text", "Résumé.pdf"), "Resume pdf")
