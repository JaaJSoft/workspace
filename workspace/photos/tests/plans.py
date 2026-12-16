"""SQLite's plan of the queries a call makes, as they ran."""

from django.db import connection


def plans(run):
    """``(sql, plan)`` of each SELECT *run* makes, the plan as its steps.

    Explained with its parameters bound, as the query ran. Written into the
    SQL, two parameters of one value are two equal constants, and SQLite
    plans from that: a cursor's ``date < X OR (date = X AND ...)`` then gets
    the range that no bound statement gets.
    """
    ran = []

    def record(execute, sql, params, many, context):
        ran.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        run()
    explained = []
    for sql, params in ran:
        if not sql.startswith("SELECT"):
            continue
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN QUERY PLAN " + sql, params)
            explained.append((sql, [row[-1] for row in cursor.fetchall()]))
    return explained
