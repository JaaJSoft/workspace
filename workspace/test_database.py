"""The migrated test database, kept from one run to the next.

Creating the test database replays every migration of the project, 30 to 40
seconds for a module whose own tests take two. The result only depends on a
few files, so it is saved once as an SQLite file named after a hash of them
(``fingerprint``) and the next run starts from a copy. ``migrate`` still runs
on that copy: it finds nothing to apply, and its ``post_migrate`` receivers
see every run as they always did.

The hash is what makes the copy safe to reuse, so it takes more than the
migrations: whatever they import from the project, the settings the environment
decides for them, the code the schema receivers run, and the lockfile, for the
migrations of the installed packages.
``WORKSPACE_TEST_DB_CACHE=0`` starts from an empty database instead. A run on
PostgreSQL or with ``--keepdb`` never uses the cache.

Run as a script, this file prints the fingerprint, which names the cache entry
in CI. It then runs before anything is installed: standard library only, and
no import from the project.
"""

import ast
import contextlib
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import regex

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / ".cache" / "test-db"

# How many migrated databases stay on disk: one per branch worked on lately.
KEPT = 5

# What ``migrate`` runs besides the migrations: the backend, the receivers that
# restore the full-text triggers and set the vacuum mode, and the settings that
# say which apps have migrations at all.
SCHEMA_CODE = (
    "workspace/common/apps.py",
    "workspace/common/db/**/*.py",
    "workspace/common/search/*.py",
    "workspace/common/vectors/*.py",
    "workspace/core/services/sqlite_maintenance.py",
    "workspace/settings/apps.py",
    "workspace/settings/db.py",
    "workspace/test_database.py",
)
# The environment variables a migration behaves differently without: the default
# AI assistant is only created where AI is configured.
SCHEMA_ENVIRONMENT = ("AI_API_KEY",)
_INDEX_DECLARATION = regex.compile(r"\b\w*(?:Fulltext|Vector)Index\(")
_PROJECT_IMPORT = regex.compile(r"^\s*(?:from|import)\s+workspace\.", regex.M)


def _project_imports(source, root):
    """The files of the project a migration imports from."""
    if not _PROJECT_IMPORT.search(source):
        return
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            # The name imported may be a module of the package named.
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        else:
            continue
        for name in names:
            if name.startswith("workspace."):
                path = root.joinpath(*name.split("."))
                yield from (path.with_suffix(".py"), path / "__init__.py")


def schema_files(root=ROOT):
    """Every file the migrated schema depends on, sorted."""
    files = {root / "uv.lock"}
    for pattern in SCHEMA_CODE:
        files.update(root.glob(pattern))
    for path in root.glob("workspace/*/migrations/*.py"):
        files.add(path)
        files.update(_project_imports(path.read_text(encoding="utf-8"), root))
    # The receivers read the live declarations of the indexes.
    for path in root.glob("workspace/*/**/*.py"):
        if {"tests", "migrations"}.isdisjoint(path.parts) and (
            _INDEX_DECLARATION.search(path.read_text(encoding="utf-8"))
        ):
            files.add(path)
    return sorted(path for path in files if path.is_file())


def fingerprint(root=ROOT):
    """A hash of what the migrated database is made of."""
    # What this SQLite supports decides what a migration creates: a vector
    # table needs an interpreter that can load the extension.
    loads_extensions = hasattr(sqlite3.Connection, "enable_load_extension")
    digest = hashlib.sha256(f"{sqlite3.sqlite_version} {loads_extensions}".encode())
    for name in SCHEMA_ENVIRONMENT:
        digest.update(f"{name} {bool(os.environ.get(name))}".encode())
    for path in schema_files(root):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:32]


def saved_database():
    """Where the database migrated from the current files is kept."""
    return CACHE_DIR / f"{fingerprint()}.sqlite3"


def _copy(source, target):
    with contextlib.closing(sqlite3.connect(source)) as connection:
        connection.backup(target)


def _save(connection, saved):
    """Keep the database just migrated, for the next run."""
    if connection.settings_dict["NAME"] != connection.creation._get_test_db_name():
        raise RuntimeError("Refusing to save a database that is not the test one")
    saved.parent.mkdir(parents=True, exist_ok=True)
    # Written aside, then renamed: runs started together each write their own,
    # and none reads another's half-written file.
    handle, partial = tempfile.mkstemp(dir=saved.parent, suffix=".partial")
    os.close(handle)
    with contextlib.closing(sqlite3.connect(partial)) as target:
        connection.ensure_connection()
        connection.connection.backup(target)
    os.replace(partial, saved)
    by_age = sorted(saved.parent.glob("*.sqlite3"), key=os.path.getmtime)
    for old in by_age[:-KEPT]:
        old.unlink(missing_ok=True)


def _uses_cache(connection, aliases):
    return (
        connection.vendor == "sqlite"
        # A run whose tests use no database creates none: the connection still
        # points at the developer's own.
        and (aliases is None or connection.alias in aliases)
        and connection.settings_dict["TEST"]["MIGRATE"] is not False
        and os.environ.get("WORKSPACE_TEST_DB_CACHE") != "0"
    )


def create_databases(create, connection, aliases=None):
    """Call ``create(keepdb)``, the runner's own creation of the test
    databases, on a copy of the saved database when there is one, and save
    what it migrated when there is none. ``aliases`` are the databases the
    tests of the run use, all of them when None."""
    if not _uses_cache(connection, aliases):
        return create(False)
    saved = saved_database()
    if not saved.is_file():
        created = create(False)
        _save(connection, saved)
        return created

    name = connection.creation._get_test_db_name()
    if not connection.creation.is_in_memory_db(name):
        for suffix in ("-wal", "-shm"):
            Path(f"{name}{suffix}").unlink(missing_ok=True)
        shutil.copyfile(saved, name)
        # Django deletes a file already there unless told to keep it.
        return create(True)
    # A shared in-memory database lives as long as one connection to it: this
    # one holds the copy until Django has opened its own.
    with contextlib.closing(sqlite3.connect(name, uri=True)) as holder:
        _copy(saved, holder)
        return create(False)


if __name__ == "__main__":
    sys.stdout.write(fingerprint() + "\n")
