"""Under gevent, the WAL is copied into the database off the event loop.

Left to itself, SQLite checkpoints inside a COMMIT: the one that takes the WAL
past a thousand pages copies them all into the database, and waits for the
disk to have them. On an SD card that is a few hundred scattered writes and
two syncs, seconds at worst, spent inside the sqlite3 call where gevent cannot
switch: one request's commit holds still every other request of its worker,
reads included.

So a connection that wrote only counts what is left to copy when its request
closes it, and past the same thousand pages hands the copy to a thread of
gevent's pool. sqlite3 releases the GIL while it runs, and a PASSIVE
checkpoint, which does nearly all of the copy, holds up no reader or writer.

Without gevent nothing changes: a Celery child runs one task at a time, and
the commit that checkpoints delays nobody else.
"""

import os
import sqlite3

from .write_turns import gevent_patched

# Before 3.51, SQLite takes the NOOP mode for a PASSIVE one: asking how much
# there is to copy would copy it, on the event loop.
CAN_COUNT = sqlite3.sqlite_version_info >= (3, 51)

# SQLite's own default for wal_autocheckpoint.
CHECKPOINT_PAGES = 1000
# A WAL starts over once a checkpoint leaves nothing in it. While another
# process keeps writing none does, however often it copies: past this many
# pages, copied or not, the end of the copy is made without writers.
LONG_WAL_PAGES = 4000
# Past this many a commit checkpoints by itself all the same: should the thread
# fail or fall behind, the WAL stays bounded. 64 MB, the journal_size_limit of
# workspace/settings/db.py.
INLINE_PAGES = 16000

_checkpointers = {}


class Checkpointer:
    """Checkpoints of one database by one process, one at a time."""

    def __init__(self, database, uri):
        self._database = database
        self._uri = uri
        self._running = False

    def after_write(self, raw):
        """Have the WAL copied if enough waits in it. *raw* is in no transaction."""
        if self._running:
            return
        _, pages, copied = raw.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()
        if pages - copied < CHECKPOINT_PAGES and pages < LONG_WAL_PAGES:
            return
        from gevent import get_hub

        self._running = True
        try:
            get_hub().threadpool.spawn(self._run)
        except BaseException:
            self._running = False
            raise

    def _run(self):
        # In a thread of its own, outside gevent: nothing here may log or take
        # a lock gevent patched. A failure is left to the next write to retry.
        try:
            raw = sqlite3.connect(self._database, uri=self._uri, timeout=0)
            try:
                checkpoint(raw)
            finally:
                raw.close()
        except sqlite3.Error:
            pass
        finally:
            self._running = False


def checkpoint(raw):
    """Copy the WAL, down to its last page once it is long.

    Each pass has only what was committed during the one before it, so the last,
    FULL, which holds the write lock, has next to nothing to copy.
    """
    before = None
    for mode in ("PASSIVE", "PASSIVE", "FULL"):
        busy, pages, copied = raw.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
        # The same count twice: an open reader still needs the rest.
        if busy or copied in (pages, before) or pages < LONG_WAL_PAGES:
            return
        before = copied


def checkpointer(conn_params):
    """The checkpointer of a new connection, None when SQLite does it itself."""
    if not CAN_COUNT or not gevent_patched():
        return None
    database = conn_params["database"]
    pid = os.getpid()
    entry = _checkpointers.get(database)
    # Inherited across fork: the parent's checkpoint is not this process's.
    if entry is None or entry[0] != pid:
        entry = _checkpointers[database] = (
            pid,
            Checkpointer(database, conn_params.get("uri", False)),
        )
    return entry[1]
