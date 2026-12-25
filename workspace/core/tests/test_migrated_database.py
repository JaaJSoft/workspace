"""The migrated test database a run starts from (``workspace.test_database``).

A copy reused past the change it should have followed would have the suite
pass or fail on a schema that is not the code's, so what these tests pin down
is when the saved database is *not* used.
"""

import contextlib
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from workspace import test_database
from workspace.test_database import (
    ROOT,
    SCHEMA_ENVIRONMENT,
    create_databases,
    fingerprint,
)


class TemporaryDirectoryTestCase(SimpleTestCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)


class FingerprintTests(TemporaryDirectoryTestCase):
    def setUp(self):
        super().setUp()
        self._write("uv.lock", "django 6")
        self._write(
            "workspace/notes/migrations/0001_initial.py",
            "from workspace.common.uuids import new_uuid\n"
            "from workspace.common import folding\n",
        )
        self._write("workspace/common/uuids.py", "def new_uuid(): ...")
        self._write("workspace/common/folding.py", "")
        self._write("workspace/notes/search.py", "NOTES = FulltextIndex('notes')")
        self._write("workspace/notes/text.py", "TEXT = DerivedFulltextIndex('text')")
        self._write("workspace/notes/vectors.py", "NEAR = VectorIndex('near')")
        self._write("workspace/notes/views.py", "def index(request): ...")

    def _write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_it_follows_everything_the_schema_is_made_of(self):
        for name in (
            "uv.lock",
            "workspace/notes/migrations/0001_initial.py",
            # Imported by the migration, a name or a whole module.
            "workspace/common/uuids.py",
            "workspace/common/folding.py",
            # Each declares an index the receivers create.
            "workspace/notes/search.py",
            "workspace/notes/text.py",
            "workspace/notes/vectors.py",
        ):
            with self.subTest(name):
                before = fingerprint(self.root)
                text = (self.root / name).read_text(encoding="utf-8")
                self._write(name, text + "\n# changed")
                self.assertNotEqual(fingerprint(self.root), before)

    def test_it_follows_a_new_migration(self):
        before = fingerprint(self.root)
        self._write("workspace/notes/migrations/0002_title.py", "")
        self.assertNotEqual(fingerprint(self.root), before)

    def test_code_the_schema_does_not_read_leaves_it_alone(self):
        before = fingerprint(self.root)
        self._write("workspace/notes/views.py", "def index(request): return 1")
        self.assertEqual(fingerprint(self.root), before)

    def test_it_follows_whether_the_environment_changes_a_migration(self):
        with patch.dict(os.environ, {"AI_API_KEY": ""}):
            without = fingerprint(self.root)
        with patch.dict(os.environ, {"AI_API_KEY": "one key"}):
            with_one = fingerprint(self.root)
        with patch.dict(os.environ, {"AI_API_KEY": "another key"}):
            with_another = fingerprint(self.root)

        self.assertNotEqual(without, with_one)
        self.assertEqual(with_one, with_another)

    def test_every_setting_a_migration_reads_is_followed(self):
        """One the environment decides goes in ``SCHEMA_ENVIRONMENT``."""
        same_everywhere = {"AUTH_USER_MODEL", "KNOX_TOKEN_MODEL"}
        read = {
            name
            for path in ROOT.glob("workspace/*/migrations/*.py")
            for name in re.findall(
                r"\bsettings\.([A-Z_]+)", path.read_text(encoding="utf-8")
            )
        }

        self.assertEqual(read - same_everywhere, set(SCHEMA_ENVIRONMENT))

    def test_the_files_named_by_hand_are_in_the_tree(self):
        """A pattern left behind by a move would match nothing, silently."""
        for pattern in test_database.SCHEMA_CODE:
            with self.subTest(pattern):
                self.assertTrue(any(test_database.ROOT.glob(pattern)))


class SavedDatabaseTests(TemporaryDirectoryTestCase):
    """On a stand-in for Django's connection, over real SQLite files."""

    def setUp(self):
        super().setUp()
        for patcher in (
            patch.object(test_database, "CACHE_DIR", self.root / "saved"),
            patch.object(test_database, "fingerprint", lambda: self.hash),
            patch.dict(os.environ, {"WORKSPACE_TEST_DB_CACHE": "1"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.hash = "one"
        self.name = str(self.root / "test.sqlite3")
        self.calls = []

    def _connection(self, **overrides):
        opened = sqlite3.connect(self.root / "opened.sqlite3")
        self.addCleanup(opened.close)
        opened.execute("CREATE TABLE IF NOT EXISTS migrated (id)")
        return SimpleNamespace(
            **{
                "vendor": "sqlite",
                "alias": "default",
                "settings_dict": {"NAME": self.name, "TEST": {"MIGRATE": True}},
                "creation": SimpleNamespace(
                    _get_test_db_name=lambda: self.name,
                    is_in_memory_db=lambda name: False,
                ),
                "ensure_connection": lambda: None,
                "connection": opened,
                **overrides,
            }
        )

    def _create(self, connection=None, aliases=None):
        """What each call found under the test database's name."""

        def create(keepdb):
            tables = []
            if Path(self.name).exists():
                with contextlib.closing(sqlite3.connect(self.name)) as database:
                    tables = [
                        r[0]
                        for r in database.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'table'"
                        )
                    ]
            self.calls.append((keepdb, tables))

        create_databases(create, connection or self._connection(), aliases)

    def _saved(self):
        return sorted(path.name for path in (self.root / "saved").glob("*"))

    def test_the_second_run_starts_from_what_the_first_migrated(self):
        self._create()
        self._create()

        self.assertEqual(self.calls, [(False, []), (True, ["migrated"])])
        self.assertEqual(self._saved(), ["one.sqlite3"])

    def test_a_changed_schema_starts_from_nothing(self):
        self._create()
        self.hash = "two"
        self._create()

        self.assertEqual(self.calls, [(False, []), (False, [])])
        self.assertEqual(self._saved(), ["one.sqlite3", "two.sqlite3"])

    def test_the_copy_does_not_inherit_the_log_of_a_killed_run(self):
        self._create()
        log = Path(f"{self.name}-wal")
        log.write_bytes(b"left by a killed run")
        self._create()

        self.assertFalse(log.exists())

    def test_nothing_is_kept_when_the_cache_does_not_apply(self):
        cases = {
            "another database": ({"vendor": "postgresql"}, None),
            "a run whose tests use none": ({}, {}),
            "tests without migrations": (
                {"settings_dict": {"NAME": self.name, "TEST": {"MIGRATE": False}}},
                None,
            ),
        }
        for name, (overrides, aliases) in cases.items():
            with self.subTest(name):
                self._create(self._connection(**overrides), aliases)
                self.assertEqual(self._saved(), [])
        with patch.dict(os.environ, {"WORKSPACE_TEST_DB_CACHE": "0"}):
            self._create()
            self.assertEqual(self._saved(), [])

    def test_a_database_that_is_not_the_test_one_is_never_saved(self):
        """The connection still names the developer's own when no test
        database was created."""
        connection = self._connection(
            settings_dict={"NAME": "db.sqlite3", "TEST": {"MIGRATE": True}}
        )
        with self.assertRaises(RuntimeError):
            self._create(connection)
        self.assertEqual(self._saved(), [])

    def test_only_the_latest_databases_stay_on_disk(self):
        for number in range(test_database.KEPT + 2):
            self.hash = f"hash-{number}"
            self._create()
            os.utime(self.root / "saved" / f"{self.hash}.sqlite3", (number, number))

        self.assertEqual(len(self._saved()), test_database.KEPT)
        self.assertNotIn("hash-0.sqlite3", self._saved())
        self.assertIn(f"{self.hash}.sqlite3", self._saved())
