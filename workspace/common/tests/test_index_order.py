import sqlite3
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FullResultSet
from django.db import connection
from django.test import TestCase

from workspace.common.index_order import (
    ORDER_KEPT_FROM,
    _NeverByTheEstimate,
    in_index_order,
)

ON_SQLITE = skipUnless(connection.vendor == "sqlite", "SQLite's planner")
BEFORE_THE_FIX = skipUnless(
    connection.vendor == "sqlite" and sqlite3.sqlite_version_info < ORDER_KEPT_FROM,
    "A SQLite that forgets the ORDER BY at one estimate",
)

# Enough conditions, each a notch of the planner's estimate, to walk it from
# where a page starts down past the one value older planners trip on.
NOTCHES = 30


def _on_sqlite(*version):
    return patch("sqlite3.dbapi2.sqlite_version_info", version)


class HintTests(TestCase):
    """What ``in_index_order`` adds to a query, and for which database."""

    @ON_SQLITE
    def test_sqlite_before_3_47_is_told_the_condition_never_holds(self):
        groups = in_index_order(Group.objects.all())

        with _on_sqlite(3, 46, 1):
            sql = str(groups.query)

        self.assertIn(
            'WHERE likelihood("auth_group"."id" = ("auth_group"."id"), 0.0)', sql
        )

    @ON_SQLITE
    def test_a_sqlite_that_keeps_the_order_gets_the_query_as_it_was(self):
        groups = Group.objects.filter(name="Family")

        with _on_sqlite(*ORDER_KEPT_FROM):
            self.assertEqual(str(in_index_order(groups).query), str(groups.query))

    @ON_SQLITE
    def test_through_a_relation_the_condition_is_on_that_table(self):
        permissions = in_index_order(Permission.objects.all(), "content_type__model")

        with _on_sqlite(3, 46, 1):
            sql = str(permissions.query)

        self.assertIn(
            'likelihood("django_content_type"."model" = '
            '("django_content_type"."model"), 0.0)',
            sql,
        )

    def test_a_key_django_reads_off_the_foreign_key_is_refused(self):
        # "content_type__pk" is auth_permission.content_type_id: the table
        # the page looks up by key would be the one named.
        with self.assertRaisesMessage(ValueError, "not read from the related table"):
            in_index_order(Permission.objects.all(), "content_type__pk")

    def test_a_key_read_through_an_outer_join_is_refused(self):
        # A content type without a permission has no row on the other side:
        # the condition would be null there and take the content type out,
        # on the one database that is sent it.
        with self.assertRaisesMessage(ValueError, "outer join"):
            in_index_order(ContentType.objects.all(), "permission__pk")

    def test_a_column_that_can_be_null_is_refused(self):
        with self.assertRaisesMessage(ValueError, "can be null"):
            in_index_order(get_user_model().objects.all(), "last_login")

    def test_another_database_gets_no_condition(self):
        # What a compiler without a form of its own for it runs into: the
        # condition matches every row, and the WHERE clause leaves it out.
        compiler = Group.objects.all().query.get_compiler(connection=connection)

        with self.assertRaises(FullResultSet):
            _NeverByTheEstimate("pk").as_sql(compiler, connection)

    @ON_SQLITE
    def test_the_rows_are_the_same(self):
        for name in ("Family", "Friends", "Work"):
            Group.objects.create(name=name)
        groups = Group.objects.filter(name__gt="Family").order_by("-name")

        with _on_sqlite(3, 46, 1):
            hinted = list(in_index_order(groups))

        self.assertEqual(hinted, list(groups))
        self.assertEqual([group.name for group in hinted], ["Work", "Friends"])


@ON_SQLITE
class PlanTests(TestCase):
    """A page read from an index, each row joined by key to another table:
    the shape an older SQLite reads whole and sorts at one of its estimates.

    The permissions of one content type, by codename: the unique index on
    (content type, codename) holds the order, and the content type is looked
    up by its key.
    """

    def setUp(self):
        self.content_type = ContentType.objects.get_for_model(Group)

    def _pages(self):
        """The same page under more and more conditions, each lowering the
        planner's estimate by a notch."""
        page = Permission.objects.filter(
            content_type=self.content_type,
            content_type__app_label="auth",
            codename__lt="view",
        )
        for notch in range(NOTCHES):
            yield page.order_by("-codename")
            page = page.exclude(name=f"none {notch}")

    def _sorted(self, pages):
        return [
            number
            for number, page in enumerate(pages)
            if "TEMP B-TREE" in page[:3].explain()
        ]

    def test_a_page_keeps_to_the_index_at_every_estimate(self):
        pages = [in_index_order(page) for page in self._pages()]

        self.assertEqual(self._sorted(pages), [])
        self.assertIn("auth_permission_content_type_id_codename", pages[0].explain())

    @BEFORE_THE_FIX
    def test_without_it_one_estimate_sorts_the_page(self):
        # The control: the walk does cross the estimate at which this SQLite
        # leaves the ORDER BY out.
        self.assertEqual(len(self._sorted(self._pages())), 1)
