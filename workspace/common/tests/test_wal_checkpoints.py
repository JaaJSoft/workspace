"""The WAL copied into the database off a gevent worker's event loop."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from workspace.common.db.pooled_sqlite import checkpoints

ROOT = Path(checkpoints.__file__).resolve().parents[4]

# One request writes more pages than a checkpoint waits for, then closes its
# connection. The checkpoint is made to last, as on a slow disk, while another
# greenlet ticks.
WORKER = r"""
import json
import sys
import threading
import time

from gevent import monkey

sleep_in_thread = time.sleep
main_thread = threading.get_native_id()
monkey.patch_all()

import django
import gevent
from django.conf import settings

settings.configure(
    DATABASES={
        "default": {
            "ENGINE": "workspace.common.db.pooled_sqlite",
            "NAME": sys.argv[1],
            "OPTIONS": {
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

from workspace.common.db.pooled_sqlite import checkpoints

original = checkpoints._copy
threads = []


def slow_copy(path):
    threads.append(threading.get_native_id())
    sleep_in_thread(0.5)
    original(path)


checkpoints._copy = slow_copy


def write(pages):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE TABLE IF NOT EXISTS t (body BLOB)")
        cursor.execute("INSERT INTO t VALUES (zeroblob(%s))", [pages * 4096])


def counts():
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA wal_checkpoint(NOOP)")
        return cursor.fetchone()[1:]


write(100)
connection.close()
gevent.sleep(0.1)
after_a_small_write = len(threads)

write(1200)
waiting = counts()
connection.close()

gaps = []
last = time.monotonic()
for _ in range(100):
    gevent.sleep(0.02)
    now = time.monotonic()
    gaps.append(now - last)
    last = now
    if len(threads) and counts()[0] == counts()[1]:
        break
copied = counts()
connection.close()
gevent.sleep(0.1)
print(
    json.dumps(
        {
            "after_a_small_write": after_a_small_write,
            "waiting": waiting,
            "off_the_loop": [thread != main_thread for thread in threads],
            "longest_gap": max(gaps),
            "copied": copied,
        }
    )
)
"""


@unittest.skipUnless(checkpoints.CAN_COUNT, "SQLite before 3.51 checkpoints by itself")
class CheckpointThreadTests(unittest.TestCase):
    def test_a_thread_checkpoints_what_a_request_wrote(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-c", WORKER, str(Path(tmp) / "db.sqlite3")],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout.strip().splitlines()[-1])

        self.assertEqual(outcome["after_a_small_write"], 0)
        # The commit left the pages in the WAL, where SQLite would have copied
        # them itself past a thousand.
        pages, copied = outcome["waiting"]
        self.assertGreater(pages, 1000)
        self.assertEqual(copied, 0)
        # Once: the last request found nothing left to copy.
        self.assertEqual(outcome["off_the_loop"], [True])
        self.assertLess(outcome["longest_gap"], 0.3)
        self.assertEqual(outcome["copied"][0], outcome["copied"][1])


@unittest.skipUnless(checkpoints.CAN_COUNT, "SQLite before 3.51 checkpoints by itself")
class CopyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "db.sqlite3")
        self.writer = self.connect()
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("CREATE TABLE t (body BLOB)")
        self.write()

    def connect(self):
        raw = sqlite3.connect(self.path, isolation_level=None, timeout=0)
        self.addCleanup(raw.close)
        return raw

    def write(self):
        self.writer.execute("INSERT INTO t VALUES (zeroblob(40960))")

    def pages(self):
        return self.writer.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()[1]

    def test_the_wal_starts_over_even_if_a_writer_commits_during_the_copy(self):
        test = self

        class Copier(sqlite3.Connection):
            def execute(self, sql):
                result = super().execute(sql)
                if "PASSIVE" in sql:
                    test.write()
                return result

        before = self.pages()
        connect = partial(sqlite3.connect, factory=Copier)
        with patch.object(checkpoints.sqlite3, "connect", connect):
            checkpoints._copy(self.path)
        self.write()

        self.assertLessEqual(self.pages(), before)

    def test_an_open_reader_holds_up_neither_the_copy_nor_a_writer(self):
        reader = self.connect()
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM t").fetchone()
        self.write()
        started = time.monotonic()

        checkpoints._copy(self.path)
        self.write()

        self.assertLess(time.monotonic() - started, 1)

    def test_a_writer_in_a_transaction_is_not_disturbed(self):
        self.writer.execute("BEGIN IMMEDIATE")

        checkpoints._copy(self.path)
        self.write()
        self.writer.execute("COMMIT")

        self.assertEqual(self.writer.execute("SELECT count(*) FROM t").fetchone(), (2,))

    def test_a_connection_in_a_transaction_or_closed_is_left_alone(self):
        self.writer.execute("BEGIN IMMEDIATE")
        checkpoints.checkpoint_if_due(self.writer)
        self.writer.execute("COMMIT")
        self.writer.close()
        checkpoints.checkpoint_if_due(self.writer)
