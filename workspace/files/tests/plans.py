"""Whether a query walks every live file of the instance, read from SQLite's
program.

Without statistics (a database ``PRAGMA optimize`` has not analyzed yet),
SQLite rates ``deleted_at IS NULL`` the narrowest condition of a query on the
files and plans it from that index: every live file of every user, for a
listing of ten.
"""

from django.db import connection
from django.test.utils import CaptureQueriesContext

from workspace.files.models import File

# A cursor that opens a b-tree, and the steps that read one whole.
_OPENS = {"OpenRead", "ReopenIdx"}
_WALKS = {"Rewind", "Last", "Count"}


def instance_walks(run):
    """The steps of the queries *run* makes that read every live file: a scan
    of the files or of one of their indexes, or a read of the index of
    ``deleted_at`` alone.

    Read from the bytecode (``EXPLAIN``), where a cursor names the b-tree it
    opens by its root page. The plan (``EXPLAIN QUERY PLAN``) names it by its
    alias, and Django gives the same alias (U0, V0) to a table of each
    subquery, so two siblings can call two tables U0. SQLite only.
    """
    table = File._meta.db_table
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, table)
        cursor.execute(
            "SELECT rootpage, name FROM sqlite_master WHERE tbl_name = %s", [table]
        )
        trees = dict(cursor.fetchall())
    trash_indexes = {
        name
        for name, constraint in constraints.items()
        if constraint["index"] and constraint["columns"] == ["deleted_at"]
    }
    if not trash_indexes:
        raise LookupError(f"No index of deleted_at alone on {table}.")

    def described(tree):
        return table if tree == table else f"{table} USING INDEX {tree}"

    with CaptureQueriesContext(connection) as captured:
        run()
    walks = []
    for query in captured.captured_queries:
        sql = query["sql"]
        if not sql.startswith("SELECT"):
            continue
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN " + sql)
            program = [step[1:5] for step in cursor.fetchall()]
        opened = {
            cursor_id: trees[root]
            for opcode, cursor_id, root, database in program
            if opcode in _OPENS and database == 0 and root in trees
        }
        walks += [
            f"SCAN {described(opened[cursor_id])}"
            for opcode, cursor_id, _root, _database in program
            if opcode in _WALKS and cursor_id in opened
        ]
        walks += [
            f"SEARCH {described(tree)}"
            for tree in sorted(set(opened.values()) & trash_indexes)
        ]
    return walks
