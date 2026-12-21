"""Under gevent, the greenlets of a process take turns at SQLite's write lock.

SQLite admits one writer at a time. A connection that finds the write lock
taken waits for it inside the sqlite3 call (the busy timeout), where gevent
cannot switch: the whole process waits with it. When the lock is held by a
greenlet of the same process - a request that began a transaction, then
waits on the cache server - that greenlet never runs again to release it.
The process stalls for the whole busy timeout, and gunicorn kills the worker
before it ends, with every request it was serving.

So when gevent has patched the process, a connection about to write first
waits for its turn among the writers of its process, the way a greenlet
waits: the others keep running meanwhile, the holder among them. A turn is
held from the statement that takes the lock until the transaction ends.

A writer of another process (a mail sync in a Celery child, the next web
worker) releases the lock without this process's help, but waiting for it
inside SQLite would hold every other request still all the same. So the one
connection whose turn it is asks for the lock without waiting, and sleeps the
way a greenlet does between two tries.

Without gevent nothing is taken: a thread waiting inside sqlite3 releases
the GIL, and the thread holding the lock carries on.
"""

import os
import sqlite3
import sys
import time
from itertools import chain, repeat

from django.db.backends.sqlite3.base import SQLiteCursorWrapper

# Statements that never take the write lock. Anything else waits for a turn,
# PRAGMAs included: one that writes nothing only takes it for that statement.
_READS = ("SELECT", "EXPLAIN")

# Seconds between two tries at a lock another process holds, the last one
# repeated: close together first, since most transactions last milliseconds.
_PAUSES = (0.001, 0.002, 0.005, 0.01, 0.02)

_turns = {}


def gevent_patched():
    monkey = sys.modules.get("gevent.monkey")
    return monkey is not None and monkey.is_module_patched("socket")


def _turns_for(database):
    pid = os.getpid()
    entry = _turns.get(database)
    # Inherited across fork: the parent's writers are not this process's.
    if entry is None or entry[0] != pid:
        from gevent.lock import Semaphore

        entry = _turns[database] = (pid, Semaphore(1))
    return entry[1]


def may_write(sql):
    return not sql.lstrip()[:7].upper().startswith(_READS)


class WriteTurn:
    """One connection's place among the writers of its process."""

    def __init__(self, turns, timeout):
        self._turns = turns
        self.timeout = timeout
        self.held = False
        # Whether the connection took a turn since it was opened.
        self.taken = False

    def take(self):
        if self.held:
            return
        if not self._turns.acquire(timeout=self.timeout):
            # What SQLite itself raises once its busy timeout runs out.
            raise sqlite3.OperationalError("database is locked")
        self.held = self.taken = True

    def settle(self, raw):
        """Hand the turn on, unless *raw* is still in a transaction."""
        if not self.held:
            return
        try:
            in_transaction = raw.in_transaction
        except sqlite3.ProgrammingError:
            # Closed, which ended its transaction.
            in_transaction = False
        if not in_transaction:
            self.release()

    def release(self):
        if self.held:
            self.held = False
            self._turns.release()


def write_turn(conn_params):
    """A turn for a new connection, None when the process does not need one."""
    if not gevent_patched():
        return None
    return WriteTurn(
        _turns_for(conn_params["database"]), conn_params.get("timeout", 5.0)
    )


class TurnTakingCursor(SQLiteCursorWrapper):
    """Waits for the connection's turn before a statement that may write."""

    turn = None

    def execute(self, query, params=None):
        turn = self.turn
        if turn is None or turn.held or not may_write(query):
            return super().execute(query, params)
        turn.take()
        try:
            return self._execute_once_unlocked(query, params)
        finally:
            turn.settle(self.connection)

    def _execute_once_unlocked(self, query, params):
        """Run a statement outside any transaction, waiting for the write lock
        without holding the process still.

        A statement refused for the lock did nothing, so it can run again.
        """
        from gevent import sleep

        raw = self.connection
        timeout = self.turn.timeout
        deadline = time.monotonic() + timeout
        raw.execute("PRAGMA busy_timeout = 0")
        try:
            for pause in chain(_PAUSES, repeat(_PAUSES[-1])):
                try:
                    return super().execute(query, params)
                except sqlite3.OperationalError as exc:
                    # The low byte: BUSY has more precise variants above it.
                    locked = exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
                    if not locked or time.monotonic() + pause > deadline:
                        raise
                sleep(pause)
        finally:
            raw.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")

    # Left to wait inside SQLite: outside a transaction each row is a write of
    # its own, and a batch refused halfway could not run again.
    def executemany(self, query, param_list):
        turn = self.turn
        if turn is None or turn.held or not may_write(query):
            return super().executemany(query, param_list)
        turn.take()
        try:
            return super().executemany(query, param_list)
        finally:
            turn.settle(self.connection)
