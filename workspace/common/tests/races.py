"""Racing a second database connection from a thread, PostgreSQL only: the
test database of SQLite is a shared-cache in-memory one, whose table locks
refuse a second connection instead of making it wait."""

import threading
import time

from django.db import connection


class _RaisingThread(threading.Thread):
    """A thread whose ``join`` raises what its target raised, so a write that
    failed in the race fails the test instead of passing its absence checks."""

    error = None

    def run(self):
        try:
            super().run()
        except BaseException as error:
            self.error = error
        finally:
            connection.close()

    def join(self, timeout=None):
        super().join(timeout)
        if self.error is not None:
            raise self.error


def in_thread(target):
    thread = _RaisingThread(target=target)
    thread.start()
    return thread


def another_connection_waits_on_a_lock(timeout=10):
    """Whether another backend is blocked on a lock, polled from this one."""
    deadline = time.monotonic() + timeout
    with connection.cursor() as cursor:
        while True:
            # Statistics views are frozen for the transaction unless cleared.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            if cursor.fetchone()[0]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
