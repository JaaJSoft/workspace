"""Under gevent, a thread copies the WAL into the database, not a commit.

SQLite makes that copy inside the COMMIT that takes the WAL past a thousand
pages. On an SD card it lasts up to seconds, inside a sqlite3 call where gevent
cannot switch: every other request of the worker waits. Here the same rule is
checked when a request closes its connection, and a thread makes the copy.
"""

import sqlite3

# SQLite's own default for wal_autocheckpoint.
CHECKPOINT_PAGES = 1000

# A commit still copies this late, so that the WAL stays bounded if the thread
# cannot do it.
FALLBACK_PAGES = 10 * CHECKPOINT_PAGES

# An older SQLite copies when asked to count (NOOP): it keeps its own rule.
CAN_COUNT = sqlite3.sqlite_version_info >= (3, 51)

_copying = set()


def checkpoint_if_due(raw):
    """Have a thread copy the WAL of *raw*'s database if it is long enough."""
    try:
        _, pages, copied = raw.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()
        if pages < CHECKPOINT_PAGES or copied == pages:
            return
        path = raw.execute("PRAGMA database_list").fetchone()[2]
    except sqlite3.Error:
        # Closed, or still in a transaction: the next request asks again.
        return
    if path not in _copying:
        from gevent import get_hub

        _copying.add(path)
        get_hub().threadpool.spawn(_copy, path)


def _copy(path):
    # Outside gevent: nothing here may log or take a lock gevent patched.
    try:
        raw = sqlite3.connect(path, timeout=0)
        try:
            # PASSIVE copies nearly everything without stopping a writer. FULL
            # stops them for the rest: the WAL only starts over once nothing
            # is left in it, which a busy writer would never let happen.
            raw.execute("PRAGMA wal_checkpoint(PASSIVE)")
            raw.execute("PRAGMA wal_checkpoint(FULL)")
        finally:
            raw.close()
    except sqlite3.Error:
        # The WAL is still long: the next request asks again.
        pass
    finally:
        _copying.discard(path)
