"""The WAL copied into the database off a gevent worker's event loop."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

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

original = checkpoints.checkpoint
threads = []


def slow_checkpoint(raw):
    threads.append(threading.get_native_id())
    sleep_in_thread(0.5)
    original(raw)


checkpoints.checkpoint = slow_checkpoint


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
print(
    json.dumps(
        {
            "after_a_small_write": after_a_small_write,
            "waiting": waiting,
            "off_the_loop": [thread != main_thread for thread in threads],
            "longest_gap": max(gaps),
            "counts": counts(),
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
        self.assertEqual(outcome["off_the_loop"], [True])
        self.assertLess(outcome["longest_gap"], 0.3)
        self.assertEqual(outcome["counts"][0], outcome["counts"][1])


class CheckpointPassesTests(unittest.TestCase):
    def passes(self, *rows):
        """The modes asked for when each checkpoint answers the next
        (busy, pages, copied) row."""
        raw = Mock()
        raw.execute.return_value.fetchone.side_effect = rows
        checkpoints.checkpoint(raw)
        return [
            call.args[0].removeprefix("PRAGMA wal_checkpoint(").rstrip(")")
            for call in raw.execute.call_args_list
        ]

    def test_a_long_wal_ends_with_a_pass_no_writer_can_outrun(self):
        self.assertEqual(
            self.passes((0, 5000, 4800), (0, 5020, 5000), (0, 5020, 5020)),
            ["PASSIVE", "PASSIVE", "FULL"],
        )

    def test_a_short_wal_never_takes_the_write_lock(self):
        self.assertEqual(self.passes((0, 1200, 1100)), ["PASSIVE"])

    def test_a_copy_that_left_nothing_is_the_last(self):
        self.assertEqual(self.passes((0, 5000, 5000)), ["PASSIVE"])

    def test_an_open_reader_is_not_waited_for(self):
        self.assertEqual(
            self.passes((0, 5000, 10), (0, 5000, 10)), ["PASSIVE", "PASSIVE"]
        )

    def test_a_checkpoint_of_another_process_is_left_alone(self):
        self.assertEqual(self.passes((1, 5000, 10)), ["PASSIVE"])
