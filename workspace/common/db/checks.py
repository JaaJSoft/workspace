"""Startup check for the SQLite the app runs on.

The image carries its own interpreter, and with it a SQLite of its day. An
install on a distribution's Python runs on the distribution's, which stays
at the version its release shipped with. An old one does not stop the app:
it plans some queries badly, which nothing shows until a table is large.
"""

import sqlite3

from django.core.checks import Warning
from django.db import connections

# SQLite plans a query with an ORDER BY twice, the second time with the row
# estimate of the first to weigh a sort. Before 3.47 (2024-10) it took an
# estimate just under one row for none at all and left the ORDER BY out: a
# page read from an index and joined by key to its rows then reads the whole
# index and sorts it. Which queries land there follows their conditions and
# the tables' statistics, so no rewording keeps one clear of it.
ORDERED_PLANS_MIN_VERSION = (3, 47)


def check_sqlite_planner(app_configs, **kwargs):
    """Warn when the SQLite build may sort a whole listing to show a page."""
    if not any(conn.vendor == "sqlite" for conn in connections.all()):
        return []
    if sqlite3.sqlite_version_info[:2] >= ORDERED_PLANS_MIN_VERSION:
        return []
    have = sqlite3.sqlite_version
    want = ".".join(str(part) for part in ORDERED_PLANS_MIN_VERSION)
    return [
        Warning(
            f"SQLite {have} can read a whole listing to show one page of it "
            f"(needs {want}+).",
            hint=(
                "The app works, and its long listings get slower as they grow. "
                "Run the image, whose interpreter brings its own SQLite, a "
                "Python that does the same (uv's), or PostgreSQL."
            ),
            id="common.W003",
        )
    ]
