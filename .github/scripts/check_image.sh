#!/usr/bin/env bash
# One check of the image `workspace:ci`, by name:
#
#   check_image.sh <sqlite|web|worker|broker|secret-key|compose>
#
# They run at the same time on one runner, so each names its containers and
# its ports apart from the others'. A Redis answers on port 6379 of the host;
# `web` and `worker` also need the migrated database (migrate_to_postgres.sh).
# No pipefail: `grep -q` leaves at its first match, and what feeds it then dies
# of a broken pipe.
set -eu

IMAGE=workspace:ci
SMOKE_KEY=smoke-test-key-not-secret
REDIS=redis://127.0.0.1:6379
POSTGRES=postgres://workspace:workspace@127.0.0.1:5432/workspace

# The image carries its own interpreter for the sake of its SQLite. On the
# default database, a SQLite the app warns about (common.W003) means the image
# went back to a distribution's.
check_sqlite() {
  docker run --rm "$IMAGE" python -c \
    'import sqlite3, sys; print("Python", sys.version.split()[0], "on SQLite", sqlite3.sqlite_version)'
  local out
  out=$(docker run --rm --network host \
    -e REDIS_URL="$REDIS" \
    -e SECRET_KEY="$SMOKE_KEY" \
    "$IMAGE" python manage.py check 2>&1) || { echo "$out"; exit 1; }
  echo "$out"
  if grep -q 'common.W003' <<< "$out"; then
    echo "The image runs a SQLite older than the app supports" >&2; exit 1
  fi
}

# The image against PostgreSQL, over HTTP.
check_web() {
  # --network host lets the container reach the postgres and redis services
  # mapped on the runner at 127.0.0.1, and the runner reach gunicorn. Port 8000
  # is the Compose deployment's.
  local site=http://127.0.0.1:8001
  docker run -d --name workspace-smoke --network host \
    -e GUNICORN_BIND=127.0.0.1:8001 \
    -e DATABASE_URL="$POSTGRES" \
    -e REDIS_URL="$REDIS" \
    -e ALLOWED_HOSTS=127.0.0.1,localhost \
    -e SECRET_KEY="$SMOKE_KEY" \
    "$IMAGE"

  trap 'echo "--- container logs ---"; \
        docker logs workspace-smoke 2>&1 || true; \
        docker rm -f workspace-smoke >/dev/null 2>&1 || true' EXIT

  # Wait for gunicorn (with gevent workers) to come up.
  for i in $(seq 1 90); do
    if curl -fsS -o /dev/null "$site/health/startup"; then
      echo "Container ready after ${i}s"
      break
    fi
    sleep 1
  done

  # /health/startup hits the DB (SELECT 1) through the gevent pool.
  # /health/ready hits DB+cache. /login renders a real template
  # against PostgreSQL-backed contenttypes + permissions.
  # The API answers compact JSON, {"status":"ok"} without whitespace;
  # the regex takes the indented form as well.
  curl -fsS "$site/health/startup" | grep -qE '"status"[[:space:]]*:[[:space:]]*"ok"'
  curl -fsS "$site/health/ready"   | grep -qE '"status"[[:space:]]*:[[:space:]]*"ok"'
  curl -fsS "$site/login"          | grep -q '<form'
}

# The worker and the scheduler, from the same image.
check_worker() {
  # The worker gets a CPU limit below the runner's core count: Celery's
  # own default would fork one child per core of the host, and the
  # pool must be sized from the limit instead.
  docker run -d --name workspace-worker --cpus 1 --network host \
    -e PROCESS_TYPE=worker \
    -e DATABASE_URL="$POSTGRES" \
    -e REDIS_URL="$REDIS" \
    -e SECRET_KEY="$SMOKE_KEY" \
    "$IMAGE"
  docker run -d --name workspace-beat --network host \
    -e PROCESS_TYPE=beat \
    -e DATABASE_URL="$POSTGRES" \
    -e REDIS_URL="$REDIS" \
    -e SECRET_KEY="$SMOKE_KEY" \
    "$IMAGE"
  # A single-node deployment runs the scheduler inside its one worker.
  docker run -d --name workspace-worker-beat --cpus 1 --network host \
    -e PROCESS_TYPE=worker \
    -e CELERY_WORKER_BEAT=1 \
    -e DATABASE_URL="$POSTGRES" \
    -e REDIS_URL="$REDIS" \
    -e SECRET_KEY="$SMOKE_KEY" \
    "$IMAGE"

  trap 'for c in workspace-worker workspace-beat workspace-worker-beat; do
          echo "--- $c logs ---"; docker logs "$c" 2>&1 || true
          docker rm -f "$c" >/dev/null 2>&1 || true
        done' EXIT

  logged() { docker logs "$1" 2>&1 | grep -q "$2"; }
  for i in $(seq 1 90); do
    if logged workspace-worker ' ready\.' && logged workspace-beat 'beat: Starting' \
      && logged workspace-worker-beat ' ready\.' && logged workspace-worker-beat 'beat: Starting'; then
      echo "Worker and scheduler up after ${i}s"
      break
    fi
    sleep 1
  done

  logged workspace-worker ' ready\.' \
    || { echo "The worker never reported ready" >&2; exit 1; }
  logged workspace-beat 'beat: Starting' \
    || { echo "The scheduler never started" >&2; exit 1; }
  logged workspace-worker 'concurrency: 1 (prefork)' \
    || { echo "The worker pool was not sized from its 1-CPU limit" >&2; exit 1; }
  logged workspace-worker-beat ' ready\.' \
    || { echo "The worker with CELERY_WORKER_BEAT=1 never reported ready" >&2; exit 1; }
  logged workspace-worker-beat 'beat: Starting' \
    || { echo "CELERY_WORKER_BEAT=1 did not start the scheduler inside the worker" >&2; exit 1; }
  if logged workspace-worker 'beat: Starting'; then
    echo "The worker without CELERY_WORKER_BEAT started a scheduler" >&2; exit 1
  fi
}

# Run a process that must refuse to start, saying why: the process, what its
# output must hold, then docker's own arguments.
refuses() {
  local process=$1 reason=$2 out status=0
  shift 2
  out=$(timeout 90 docker run --rm -e PROCESS_TYPE="$process" "$@" "$IMAGE" 2>&1) || status=$?
  if [ "$status" -eq 0 ] || [ "$status" -eq 124 ]; then
    echo "$out"; echo "PROCESS_TYPE=$process ran with: $*" >&2; exit 1
  fi
  grep -q "$reason" <<< "$out" \
    || { echo "$out"; echo "PROCESS_TYPE=$process stopped without saying why" >&2; exit 1; }
  echo "PROCESS_TYPE=$process refused to start (exit $status) with: $*"
}

# On the in-memory broker every task is dropped, each process holding a queue
# of its own: the three must say so and stop, not run idle.
check_broker() {
  for process in web worker beat; do
    refuses "$process" 'core.E001' \
      -e ALLOWED_HOSTS=127.0.0.1,localhost -e SECRET_KEY="$SMOKE_KEY"
  done
}

# The image runs with DEBUG off unless told otherwise, so a missing key or one
# anyone can read must stop every process before it serves.
check_secret-key() {
  for key in "" "change-me-to-a-real-secret-key"; do
    for process in web worker beat; do
      refuses "$process" 'SECRET_KEY is unset or still a published placeholder' \
        -e SECRET_KEY="$key" -e REDIS_URL="$REDIS"
    done
  done
}

# The file the Docker Compose guide hands out, run as is: what an operator
# gets from `docker compose up`.
check_compose() {
  local deployment=docs/deployments/docker-compose
  export WORKSPACE_IMAGE="$IMAGE" SECRET_KEY="$SMOKE_KEY" ALLOWED_HOSTS=127.0.0.1,localhost
  export COMPOSE_FILE="$deployment/docker-compose.yml" COMPOSE_PROJECT_NAME=workspace-compose

  # The .env file an operator writes next to it. An interval entry first fires
  # one interval after the scheduler starts: a short one is seen sooner.
  echo "MAIL_SYNC_INTERVAL=5" > "$deployment/.env"

  # Docker Hub's anonymous rate limit fails shared runners: the same
  # image comes from the mirror, under the name the file asks for.
  local redis
  redis=$(docker compose config --images | grep redis)
  docker pull -q "mirror.gcr.io/library/$redis"
  docker tag "mirror.gcr.io/library/$redis" "$redis"

  trap 'docker compose ps -a; docker compose logs --no-color || true
        docker compose down -v -t 1 >/dev/null 2>&1 || true' EXIT
  docker compose up -d

  for i in $(seq 1 120); do
    if curl -fsS -o /dev/null http://127.0.0.1:8000/health/startup; then
      echo "Compose deployment ready after ${i}s"
      break
    fi
    sleep 1
  done
  curl -fsS http://127.0.0.1:8000/health/ready | grep -qE '"status"[[:space:]]*:[[:space:]]*"ok"'

  # Sent from the web container, run by the worker, its result read
  # back through Redis: the round trip of every task a request sends.
  docker compose exec -T web python manage.py shell -c '
from workspace.celery import app
result = app.send_task("core.db_maintenance")
print("Task result:", result.get(timeout=60))
'

  scheduled_ran() {
    docker compose logs --no-color celery-worker 2>&1 \
      | grep -q 'mail.sync_all_accounts\[.*\] succeeded'
  }
  for i in $(seq 1 120); do
    if scheduled_ran; then
      echo "The worker ran a task sent by the scheduler after ${i}s"
      break
    fi
    sleep 1
  done
  scheduled_ran || { echo "No task from the scheduler reached the worker" >&2; exit 1; }
}

"check_${1:?the check to run}"
