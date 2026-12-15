"""The pooled SQLite backend: what a connection handed back to the pool keeps,
and what it must not carry into the next request.

Each test opens its own SQLite file, whatever database the suite runs on.
"""

import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from django.db.utils import ConnectionHandler

from workspace.common.db.pooled_sqlite import base as pooled
from workspace.common.folding import SQLITE_FUNCTION
from workspace.common.vectors.sqlite import sqlite_vec_loadable


def is_open(raw):
    """Whether a sqlite3 connection still answers: a closed one refuses."""
    try:
        raw.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return False
    return True


class PooledSqliteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(pooled.close_idle_connections)
        self.path = Path(tmp.name) / "db.sqlite3"

    def wrapper(self, pool_size=2, *, close_on_cleanup=True):
        """A connection to the test's file, as one request of a worker holds it."""
        config = {
            "ENGINE": "workspace.common.db.pooled_sqlite",
            "NAME": str(self.path),
            "OPTIONS": {
                "pool_size": pool_size,
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA cache_size=-8000",
            },
        }
        db = ConnectionHandler({"default": config})["default"]
        if close_on_cleanup:
            self.addCleanup(db.close)
        return db

    def pragma(self, db, name):
        with db.cursor() as cursor:
            return cursor.execute(f"PRAGMA {name}").fetchone()[0]

    def test_the_next_request_takes_the_connection_the_last_one_closed(self):
        first = self.wrapper()
        first.ensure_connection()
        raw = first.connection
        first.close()

        second = self.wrapper()
        second.ensure_connection()

        self.assertIs(second.connection, raw)
        self.assertTrue(second.reused_from_pool)

    def test_a_connection_closed_in_one_thread_serves_the_next(self):
        # Under gevent each request is a greenlet with its own wrapper, the
        # way each thread is here.
        raws = []

        def request():
            db = self.wrapper(close_on_cleanup=False)
            with db.cursor() as cursor:
                cursor.execute("SELECT 1")
            raws.append(db.connection)
            db.close()

        for _ in range(2):
            thread = threading.Thread(target=request)
            thread.start()
            thread.join()

        self.assertIs(raws[0], raws[1])

    def test_a_connection_closed_in_a_transaction_is_closed_for_good(self):
        db = self.wrapper()
        with db.cursor() as cursor:
            cursor.execute("CREATE TABLE t (x)")
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("INSERT INTO t VALUES (1)")
        raw = db.connection
        db.close()

        with self.assertRaises(sqlite3.ProgrammingError):
            raw.execute("SELECT 1")
        other = self.wrapper()
        with other.cursor() as cursor:
            self.assertEqual(cursor.execute("SELECT count(*) FROM t").fetchone()[0], 0)
        self.assertFalse(other.reused_from_pool)

    def test_an_unfinished_read_does_not_hold_back_checkpoints_from_the_pool(self):
        db = self.wrapper()
        with db.cursor() as cursor:
            cursor.execute("CREATE TABLE t (x)")
            cursor.executemany("INSERT INTO t VALUES (%s)", [(i,) for i in range(10)])
        unfinished = db.cursor()
        unfinished.execute("SELECT x FROM t")
        unfinished.fetchone()
        db.close()

        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        other.execute("INSERT INTO t VALUES (99)")
        other.commit()
        busy, _, _ = other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()

        self.assertEqual(busy, 0)

    def test_a_reused_connection_is_set_up_again(self):
        db = self.wrapper()
        with db.cursor() as cursor:
            cursor.execute("PRAGMA foreign_keys = OFF")
            cursor.execute("PRAGMA cache_size = -100")
        db.close()

        again = self.wrapper()
        again.ensure_connection()

        self.assertTrue(again.reused_from_pool)
        self.assertEqual(self.pragma(again, "foreign_keys"), 1)
        self.assertEqual(self.pragma(again, "cache_size"), -8000)

    def test_a_reused_connection_keeps_the_functions_of_a_new_one(self):
        db = self.wrapper()
        db.ensure_connection()
        db.close()

        again = self.wrapper()
        with again.cursor() as cursor:
            folded = cursor.execute(f"SELECT {SQLITE_FUNCTION}('Réunion')").fetchone()
            if sqlite_vec_loadable():
                cursor.execute("SELECT vec_version()")

        self.assertTrue(again.reused_from_pool)
        self.assertEqual(folded[0], "reunion")

    def test_the_pool_keeps_at_most_its_size(self):
        held = [self.wrapper(pool_size=2) for _ in range(4)]
        for db in held:
            db.ensure_connection()
        raws = [db.connection for db in held]
        for db in held:
            db.close()

        reused = []
        for _ in range(4):
            db = self.wrapper(pool_size=2)
            db.ensure_connection()
            reused.append(db.reused_from_pool)

        self.assertEqual(reused, [True, True, False, False])
        for surplus in raws[2:]:
            with self.assertRaises(sqlite3.ProgrammingError):
                surplus.execute("SELECT 1")

    def test_a_pool_of_size_zero_closes_every_connection(self):
        db = self.wrapper(pool_size=0)
        db.ensure_connection()
        raw = db.connection
        db.close()

        again = self.wrapper(pool_size=0)
        again.ensure_connection()

        self.assertFalse(again.reused_from_pool)
        with self.assertRaises(sqlite3.ProgrammingError):
            raw.execute("SELECT 1")

    def test_a_pool_another_process_created_is_never_taken_from(self):
        db = self.wrapper()
        db.ensure_connection()
        db.close()

        with patch.object(pooled.os, "getpid", return_value=os.getpid() + 1):
            child = self.wrapper()
            child.ensure_connection()

        self.assertFalse(child.reused_from_pool)

    def test_the_backend_imports_where_there_is_no_fork(self):
        # As on Windows: neither fork() nor its hooks exist.
        script = (
            "import os; del os.fork, os.register_at_fork; "
            "import workspace.common.db.pooled_sqlite.base"
        )
        root = Path(pooled.__file__).resolve().parents[4]
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=root, capture_output=True, text=True
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(hasattr(os, "fork"), "fork() only")
    def test_a_child_inherits_no_connection_open_and_pools_none_it_inherits(self):
        # Open in the parent and closed in the child: what a Celery child does
        # with the connections it inherits.
        held = self.wrapper()
        held.ensure_connection()
        held_raw = held.connection
        idle = self.wrapper()
        idle.ensure_connection()
        idle_raw = idle.connection
        idle.close()

        pid = os.fork()
        if pid == 0:
            code = 1
            try:
                held.close()
                code = sum(is_open(raw) for raw in (idle_raw, held_raw))
            finally:
                os._exit(code)
        _, status = os.waitpid(pid, 0)

        # 0: no connection still open in the child, the idle one closed
        # before the fork.
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
