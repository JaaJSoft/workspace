"""Whether a query walks every live file of the instance, read from SQLite's
plan.

Without statistics (a database ``PRAGMA optimize`` has not analyzed yet),
SQLite rates ``deleted_at IS NULL`` the narrowest condition of a query on the
files and plans it from that index: every live file of every user, for a
listing of ten.
"""

import re

from django.db import connection
from django.test.utils import CaptureQueriesContext

from workspace.files.models import File


def instance_walks(run):
    """The plan lines of the queries *run* makes that read every live file:
    through the index of ``deleted_at`` alone, or a scan of the files.

    SQLite only.
    """
    table = File._meta.db_table
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, table)
    trash_indexes = [
        name
        for name, constraint in constraints.items()
        if constraint["index"] and constraint["columns"] == ["deleted_at"]
    ]
    if not trash_indexes:
        raise LookupError(f"No index of deleted_at alone on {table}.")
    with CaptureQueriesContext(connection) as captured:
        run()
    walks = []
    for query in captured.captured_queries:
        sql = query["sql"]
        if not sql.startswith("SELECT"):
            continue
        # Django reuses an alias (U0, V0) for a table of each subquery.
        tables = {}
        for name, alias in re.findall(r'"(\w+)" "(\w+)"', sql):
            tables.setdefault(alias, set()).add(name)
        files = {table} | {alias for alias, names in tables.items() if names == {table}}
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN QUERY PLAN " + sql)
            plan = [row[-1] for row in cursor.fetchall()]
        for line in plan:
            scanned = re.match(r"SCAN (\w+)", line)
            if (scanned and scanned.group(1) in files) or any(
                f"INDEX {index} " in line for index in trash_indexes
            ):
                walks.append(line)
    return walks
