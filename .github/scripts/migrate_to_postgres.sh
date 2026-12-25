#!/usr/bin/env bash
# The move from SQLite to PostgreSQL, end to end: migrate and seed an SQLite
# database, copy it to $1 and read it back there.
#
# It runs on a checkout of its own: the caller's is the build context of the
# image being built meanwhile, and a file written there could end up in it.
set -euo pipefail

target=${1:?the URL of the PostgreSQL database}
python="$PWD/.venv/bin/python"

checkout="${RUNNER_TEMP:?}/migration"
git worktree add --detach "$checkout" HEAD
cd "$checkout"

echo "--- Initialise the SQLite source and seed test data"
"$python" manage.py migrate
"$python" manage.py pg_migration_smoke --seed

echo "--- Migrate to PostgreSQL"
"$python" manage.py migrate_to_postgres "$target"

echo "--- Verify the migrated data on PostgreSQL"
DATABASE_URL="$target" "$python" manage.py pg_migration_smoke --verify
