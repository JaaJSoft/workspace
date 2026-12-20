from unittest import mock

from django.core import checks as django_checks
from django.test import SimpleTestCase

from workspace.common.db import checks


class SqlitePlannerCheckTests(SimpleTestCase):
    # The version branch is only reached once a connection reports sqlite, so
    # these pin the connection too: read against a PostgreSQL default database
    # the check would short-circuit, and the tests would stop testing anything.
    def _connections(self, vendor="sqlite"):
        return mock.patch.object(
            checks, "connections", mock.Mock(all=lambda: [mock.Mock(vendor=vendor)])
        )

    def _sqlite(self, *version):
        return (
            mock.patch.object(checks.sqlite3, "sqlite_version_info", version),
            mock.patch.object(
                checks.sqlite3, "sqlite_version", ".".join(map(str, version))
            ),
        )

    def _warnings(self, *version, vendor="sqlite"):
        info, text = self._sqlite(*version)
        with self._connections(vendor), info, text:
            return checks.check_sqlite_planner(None)

    def test_no_warning_from_the_first_sqlite_that_keeps_the_order(self):
        self.assertEqual(self._warnings(3, 47, 0), [])
        self.assertEqual(self._warnings(3, 55, 0), [])

    def test_warning_on_the_sqlite_a_distribution_still_ships(self):
        # Debian trixie's, and Ubuntu 24.04's.
        for version in ((3, 46, 1), (3, 45, 1)):
            with self.subTest(version=version):
                warnings = self._warnings(*version)

                self.assertEqual([w.id for w in warnings], ["common.W003"])
                self.assertIn(".".join(map(str, version)), warnings[0].msg)
                self.assertIn("3.47", warnings[0].msg)

    def test_no_warning_when_no_connection_is_sqlite(self):
        self.assertEqual(self._warnings(3, 46, 1, vendor="postgresql"), [])

    def test_the_check_runs_with_the_others(self):
        registered = django_checks.registry.registry.get_checks()

        self.assertIn(checks.check_sqlite_planner, registered)
