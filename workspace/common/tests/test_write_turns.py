"""Greenlets of a gevent process taking turns at SQLite's write lock.

Each case runs in a process of its own, patched by gevent the way gunicorn's
gevent worker patches itself, on a SQLite file set up like the default
database: every transaction takes the write lock at BEGIN.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from workspace.common.db.pooled_sqlite import base as pooled

ROOT = Path(pooled.__file__).resolve().parents[4]

# A greenlet takes the write lock and then waits, the way a request waits on
# the cache server; meanwhile another greenlet of the process writes. Once its
# transaction is over the first one waits again, the rest of its request,
# before closing its connection. A third greenlet ticks the way gunicorn's
# worker heartbeat does.
# In the "outside" scenarios the lock is held through a bare sqlite3
# connection, which takes no turn: a writer of another process.
WORKER = r"""
import json
import sqlite3
import sys
import time

from gevent import monkey

monkey.patch_all()

import django
import gevent
from django.conf import settings

scenario, path, timeout = sys.argv[1], sys.argv[2], float(sys.argv[3])
settings.configure(
    DATABASES={
        "default": {
            "ENGINE": "workspace.common.db.pooled_sqlite",
            "NAME": path,
            "OPTIONS": {
                # As workspace/settings/db.py sets them, with a busy timeout
                # short enough for a stuck process to fail the case quickly.
                "timeout": timeout,
                "transaction_mode": "IMMEDIATE",
                "init_command": "PRAGMA journal_mode=WAL",
                "pool_size": 2,
            },
        }
    },
    INSTALLED_APPS=[],
)
django.setup()

from django.db import connection, transaction


def write(name):
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO t VALUES (%s)", [name])


with connection.cursor() as cursor:
    cursor.execute("CREATE TABLE t (writer TEXT)")
connection.close()

errors = []
events = []
gaps = []
busy_timeouts = []
done = False


class Abandoned(Exception):
    pass


def holder():
    try:
        with transaction.atomic():
            write("holder")
            gevent.sleep(0.3)
            if scenario == "rollback":
                raise Abandoned
            if scenario == "closed":
                connection.close()
    except Abandoned:
        pass
    except Exception as exc:
        errors.append(f"holder: {exc}")
    gevent.sleep(0.3)
    events.append("holder done")
    connection.close()


def outside_holder():
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("BEGIN IMMEDIATE")
    raw.execute("INSERT INTO t VALUES ('holder')")
    gevent.sleep(0.6)
    raw.execute("COMMIT")
    raw.close()
    gevent.sleep(0.3)
    events.append("holder done")


def write_after_an_outside_commit():
    with connection.cursor() as reading, connection.cursor() as cursor:
        cursor.execute("INSERT INTO t VALUES ('one'), ('two')")
        # Left unfinished: the connection keeps reading what it saw here.
        reading.execute("SELECT writer FROM t")
        raw = sqlite3.connect(path)
        with raw:
            raw.execute("DELETE FROM t")
        raw.close()
        cursor.execute("INSERT INTO t VALUES ('other')")


def other():
    try:
        if scenario == "stale snapshot":
            write_after_an_outside_commit()
        elif scenario.endswith("autocommit"):
            write("other")
        else:
            with transaction.atomic():
                write("other")
        events.append("other wrote")
    except Exception as exc:
        errors.append(f"other: {exc}")
    finally:
        raw = connection.connection
        busy_timeouts.append(raw.execute("PRAGMA busy_timeout").fetchone()[0])
        connection.close()


def heartbeat():
    last = time.monotonic()
    while not done:
        gevent.sleep(0.05)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


beat = gevent.spawn(heartbeat)
if scenario == "stale snapshot":
    writers = [other]
else:
    writers = [outside_holder if scenario.startswith("outside") else holder, other]
running = []
for writer in writers:
    running.append(gevent.spawn(writer))
    gevent.sleep(0.05)
started = time.monotonic()
gevent.joinall(running)
waited = time.monotonic() - started
done = True
beat.join()

with connection.cursor() as cursor:
    rows = [row[0] for row in cursor.execute("SELECT writer FROM t ORDER BY rowid")]
print(
    json.dumps(
        {
            "errors": errors,
            "events": events,
            "rows": rows,
            "longest_gap": max(gaps),
            "busy_timeout": busy_timeouts[0],
            "waited": waited,
        }
    )
)
"""


class WriteTurnTests(unittest.TestCase):
    def run_worker(self, scenario, timeout=3):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    WORKER,
                    scenario,
                    str(Path(tmp) / "db.sqlite3"),
                    str(timeout),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def assertWorkerKeptRunning(self, outcome):
        self.assertEqual(outcome["errors"], [])
        # The heartbeat ticks every 50 ms; a process stuck in SQLite's busy
        # wait stops it for the whole busy timeout.
        self.assertLess(outcome["longest_gap"], 1)
        # The turn passed on when the transaction ended, not with the request.
        self.assertEqual(outcome["events"], ["other wrote", "holder done"])

    def test_a_writer_waits_for_the_transaction_of_another_greenlet(self):
        outcome = self.run_worker("atomic")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["holder", "other"])

    def test_a_write_outside_a_transaction_waits_its_turn_too(self):
        outcome = self.run_worker("autocommit")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["holder", "other"])

    def test_the_turn_passes_on_when_the_transaction_rolls_back(self):
        outcome = self.run_worker("rollback")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["other"])

    def test_the_turn_passes_on_when_the_connection_closes_in_a_transaction(self):
        outcome = self.run_worker("closed")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["other"])

    def test_a_writer_waits_for_another_process_without_stopping_its_own(self):
        outcome = self.run_worker("outside")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["holder", "other"])
        self.assertEqual(outcome["busy_timeout"], 3000)

    def test_a_write_outside_a_transaction_waits_for_another_process_too(self):
        outcome = self.run_worker("outside autocommit")

        self.assertWorkerKeptRunning(outcome)
        self.assertEqual(outcome["rows"], ["holder", "other"])

    def test_the_wait_for_another_process_ends_with_the_busy_timeout(self):
        outcome = self.run_worker("outside", timeout=0.3)

        self.assertEqual(outcome["errors"], ["other: database is locked"])
        self.assertEqual(outcome["rows"], ["holder"])
        self.assertEqual(outcome["busy_timeout"], 300)

    def test_a_write_no_wait_can_help_is_refused_at_once(self):
        outcome = self.run_worker("stale snapshot")

        self.assertEqual(outcome["errors"], ["other: database is locked"])
        self.assertLess(outcome["waited"], 1)
