"""SQLite, with the connections beneath Django's wrapper reused across requests.

Opening a SQLite file takes microseconds. The first statement on the new
connection does not: SQLite parses the whole schema then, every table, index
and trigger, and each statement a request runs is prepared again on an empty
statement cache. With a few hundred indexes that is milliseconds, when the
queries of a typical request take a fraction of one.

Django keeps a connection between requests (CONN_MAX_AGE) only for the thread
that opened it, and under gevent a thread is a greenlet, one per incoming HTTP
connection: a kept connection is never seen by the next request, it only waits
for the garbage collector. So the wrapper still closes at the end of every
request, and this backend pools what it closes. The sqlite3 connection goes
back to a pool of the process, and the next connection opened, in any greenlet
or thread, takes it with its schema parsed and its statements prepared.

``OPTIONS["pool_size"]`` is how many idle connections a pool keeps, each
holding its parsed schema (about 2 MB). A connection closed while the pool is
full is closed for good, and 0 turns pooling off.

The planner's statistics (``sqlite_stat1``) are read along with the schema,
and an ANALYZE run elsewhere rewrites them without changing the schema
version: a pooled connection plans with what it read when it opened until the
schema changes. Whatever refreshes them changes the schema afterwards.

Under gevent, nothing a request does with the write lock or the WAL may hold
the other requests of its worker still. The greenlets of a process take turns
at the lock, and wait for another process's outside SQLite (``write_turns``).
The WAL is copied into the database by a thread, not by the commit of a
request (``checkpoints``).
"""

import os
import sqlite3
import weakref
from collections import deque

from django.db.backends.sqlite3 import base

from .checkpoints import INLINE_PAGES, checkpointer
from .write_turns import TurnTakingCursor, write_turn

_pools = {}


class _Pool:
    """Idle connections to one database, all opened with the same parameters,
    by one process: a SQLite connection must never be used across fork."""

    def __init__(self, size):
        self.size = size
        self.pid = os.getpid()
        self.idle = deque()

    def take(self):
        try:
            return self.idle.pop()
        except IndexError:
            return None

    def give(self, raw):
        # A child closes what it inherited, rather than pool it.
        if self.pid != os.getpid():
            return False
        # Threads can overshoot the size by a connection or two between the
        # check and the append: the bound is on memory, not a hard limit.
        if len(self.idle) >= self.size:
            return False
        self.idle.append(raw)
        return True

    def close_idle(self):
        while (raw := self.take()) is not None:
            raw.close()


def _pool_for(key, size):
    pool = _pools.get(key)
    # Inherited across fork: the parent's, never to be taken from here.
    if pool is None or pool.pid != os.getpid():
        pool = _pools[key] = _Pool(size)
    return pool


def close_idle_connections():
    """Close every idle connection of every pool of this process."""
    for pool in list(_pools.values()):
        if pool.pid == os.getpid():
            pool.close_idle()


# So that a child inherits no idle connection open. Windows has no fork.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=close_idle_connections)


class DatabaseWrapper(base.DatabaseWrapper):
    # Whether the current connection came from the pool, already set up:
    # connection_created receivers read it to skip what is already done.
    reused_from_pool = False

    pool_size = 0
    _pool = None
    _write_turn = None
    _checkpointer = None

    def get_connection_params(self):
        params = super().get_connection_params()
        self.pool_size = params.pop("pool_size", 0)
        return params

    def get_new_connection(self, conn_params):
        self._cursors = weakref.WeakSet()
        if self._write_turn is None:
            self._write_turn = write_turn(conn_params)
            if self._write_turn is not None:
                # A connection dropped without being closed hands its turn on
                # once collected, as SQLite releases its lock then.
                weakref.finalize(self, self._write_turn.release)
                if not self.is_in_memory_db():
                    self._checkpointer = checkpointer(conn_params)
        self._pool = None
        if self.pool_size and not self.is_in_memory_db():
            key = repr((sorted(conn_params.items()), self.init_commands))
            self._pool = _pool_for(key, self.pool_size)
        raw = self._pool.take() if self._pool else None
        self.reused_from_pool = raw is not None
        if raw is None:
            raw = super().get_new_connection(conn_params)
            if self._checkpointer is not None:
                raw.execute(f"PRAGMA wal_autocheckpoint = {INLINE_PAGES}")
            return raw
        # Whatever ran on it before may have changed a PRAGMA (a schema
        # editor turns foreign keys off): set it up again like a new one.
        raw.execute("PRAGMA foreign_keys = ON")
        raw.execute("PRAGMA legacy_alter_table = OFF")
        for command in self.init_commands:
            if command := command.strip():
                raw.execute(command)
        return raw

    def create_cursor(self, name=None):
        cursor = self.connection.cursor(factory=TurnTakingCursor)
        cursor.turn = self._write_turn
        self._cursors.add(cursor)
        return cursor

    def _commit(self):
        try:
            return super()._commit()
        finally:
            self._settle_write_turn()

    def _rollback(self):
        try:
            return super()._rollback()
        finally:
            self._settle_write_turn()

    def _settle_write_turn(self):
        if self._write_turn is not None and self.connection is not None:
            self._write_turn.settle(self.connection)

    def _close(self):
        try:
            if self.connection is not None:
                self._checkpoint_after_write(self.connection)
                if self._hand_back(self.connection):
                    return
            super()._close()
        finally:
            if self._write_turn is not None:
                self._write_turn.release()

    def _checkpoint_after_write(self, raw):
        if self._checkpointer is None or not self._write_turn.taken:
            return
        self._write_turn.taken = False
        try:
            if not raw.in_transaction:
                self._checkpointer.after_write(raw)
        except sqlite3.Error:
            # Closing must go on: the next request that writes asks again.
            pass

    def _hand_back(self, raw):
        """Give the connection to the pool, if it can serve another request as is."""
        if self._pool is None:
            return False
        # Django closes inside an atomic block on an error, and keeps
        # pointing at the connection until the block exits.
        if self.in_atomic_block:
            return False
        try:
            if raw.in_transaction:
                return False
            # A SELECT left unfinished holds a read snapshot, which stops every
            # WAL checkpoint for as long as the connection waits in the pool.
            for cursor in list(self._cursors):
                cursor.close()
            # The page cache is only worth its memory while a request reads it.
            raw.execute("PRAGMA shrink_memory")
        except sqlite3.Error:
            return False
        return self._pool.give(raw)
