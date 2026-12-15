"""The plan reader of the query tests (``plans.instance_walks``)."""

from unittest import skipUnless

from django.db import connection
from django.test import TestCase

from .plans import instance_walks


def _query(sql):
    def run():
        with connection.cursor() as cursor:
            cursor.execute(sql)
            cursor.fetchall()

    return run


@skipUnless(connection.vendor == "sqlite", "reads SQLite's plans")
class InstanceWalksTests(TestCase):
    """Django names a table of each subquery U0, V0..., and two sibling
    subqueries can give the same alias to two tables."""

    def test_a_scan_of_the_files_under_an_alias_a_sibling_gives_another_table(self):
        walks = instance_walks(
            _query(
                'SELECT (SELECT COUNT(*) FROM "files_fileshare" "U0"'
                ' WHERE "U0"."permission" = \'view\'),'
                ' (SELECT COUNT(*) FROM "files_file" "U0"'
                ' WHERE "U0"."viewer" = \'text\')'
            )
        )

        self.assertEqual(walks, ["SCAN files_file"])

    def test_a_scan_of_another_table_under_an_alias_the_files_also_use(self):
        walks = instance_walks(
            _query(
                'SELECT (SELECT COUNT(*) FROM "files_fileshare" "U0"'
                ' WHERE "U0"."permission" = \'view\'),'
                ' (SELECT COUNT(*) FROM "files_file" "U0" WHERE "U0"."uuid" = \'0\')'
            )
        )

        self.assertEqual(walks, [])

    def test_the_index_of_the_trash_alone(self):
        walks = instance_walks(
            _query('SELECT "uuid" FROM "files_file" WHERE "deleted_at" IS NULL')
        )

        self.assertEqual(len(walks), 1)
        self.assertIn("deleted_at", walks[0])
