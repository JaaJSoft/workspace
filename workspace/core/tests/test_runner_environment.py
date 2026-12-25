"""What the test runner switches on must stay inside the test process.

Tests start real subprocesses (``manage.py migrate`` against a second alias,
a gunicorn boot). Those inherit ``os.environ``, not the runner's settings
overrides, so a switch the runner exports there reaches them without the
marker that makes it legitimate.
"""

import os
import subprocess
import sys
import unittest

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase

from workspace.test_runner import GUARDED_LIFECYCLE_MODELS, armed_row_write_guards


class SubprocessEnvironmentTests(SimpleTestCase):
    def test_a_subprocess_started_by_a_test_passes_the_system_checks(self):
        result = subprocess.run(
            [sys.executable, "manage.py", "check"],
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "workspace.settings"},
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_vault_test_suites_are_on_in_the_test_process(self):
        self.assertTrue(settings.VAULT_TEST_SUITES)
        self.assertTrue(settings.VAULT_TEST_RUNNER_ACTIVE)


class RowWriteGuardTests(SimpleTestCase):
    """The full-row-write guard is a pre_save receiver, and a receiver lives in
    the process that connected it. Under ``--parallel`` the tests run in
    workers that the default forkserver start method builds from a fresh
    import, so a guard armed only in the parent is silently off there."""

    def test_the_guard_is_armed_in_the_process_running_the_tests(self):
        self.assertEqual(
            armed_row_write_guards(), {"files.File", *GUARDED_LIFECYCLE_MODELS}
        )


class EmptyMemoryTests(SimpleTestCase):
    """User ids repeat from one test to the next, so what a test leaves in
    the in-memory cache would be read by the next as its own user's."""

    def test_a_test_starts_on_an_empty_cache(self):
        cache.set("runner:left-over", "by an earlier test")
        seen = []

        class Next(SimpleTestCase):
            def test_reads(self):
                seen.append(cache.get("runner:left-over"))

        result = unittest.TestResult()
        Next("test_reads")(result)

        self.assertEqual(result.errors + result.failures, [])
        self.assertEqual(seen, [None])


class MigratedDatabaseTests(TestCase):
    """The run may start from the database an earlier one migrated
    (``workspace.test_database``): it has to be up to date all the same."""

    def test_no_migration_is_left_to_apply(self):
        executor = MigrationExecutor(connection)

        self.assertEqual(
            executor.migration_plan(executor.loader.graph.leaf_nodes()), []
        )
