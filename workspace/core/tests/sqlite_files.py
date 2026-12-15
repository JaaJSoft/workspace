"""SQLite file databases configured like the default one.

The test database is in memory, where Django ignores ``close()`` and the
PRAGMAs about the file (WAL, mmap, auto_vacuum on a file that shrinks) do not
apply, so tests about them open a file of their own.
"""

import tempfile
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.db.utils import ConnectionHandler

from workspace.common.db.pooled_sqlite.base import close_idle_connections


@contextmanager
def file_connection(path=None, *, timeout=None):
    """A connection to a SQLite file, set up as the default database.

    A fresh file in a temporary directory unless ``path`` names one.
    ``timeout`` replaces how long opening it waits for a lock, in seconds.
    """
    with tempfile.TemporaryDirectory() as tmp:
        config = {
            **settings.DATABASES["default"],
            "NAME": str(path or Path(tmp) / "db.sqlite3"),
        }
        config.pop("TEST", None)
        if timeout is not None:
            config["OPTIONS"] = {**config["OPTIONS"], "timeout": timeout}
        db = ConnectionHandler({"default": config})["default"]
        try:
            db.ensure_connection()
            yield db
        finally:
            db.close()
            # Closing hands the connection to the backend's pool, which
            # would keep the file open once the directory is gone.
            close_idle_connections()
