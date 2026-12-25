#!/usr/bin/env bash
# Run a command while the next steps of a job go on, and collect it later:
#
#   background.sh start <name> <command> [argument...]
#   background.sh wait <name>...
#
# `wait` prints what each command wrote and fails when one of them failed, so
# a job is only as good as the commands it waits for: a `start` without its
# `wait` goes unnoticed.
set -euo pipefail

dir="${RUNNER_TEMP:?}/background"

start() {
  local name=$1
  shift
  mkdir -p "$dir"
  rm -f "$dir/$name".*
  # Every descriptor is redirected: a step ends when its output closes.
  (
    status=0
    "$@" >"$dir/$name.log" 2>&1 || status=$?
    # Written aside, then renamed: `wait` never reads half a file.
    echo "$status $SECONDS" >"$dir/$name.partial"
    mv "$dir/$name.partial" "$dir/$name.status"
  ) </dev/null >/dev/null 2>&1 &
  echo $! >"$dir/$name.pid"
}

collect() {
  local name=$1 status seconds
  if [ ! -f "$dir/$name.pid" ]; then
    echo "::error title=$name::It was never started"
    return 1
  fi
  while [ ! -f "$dir/$name.status" ]; do
    if ! kill -0 "$(<"$dir/$name.pid")" 2>/dev/null && [ ! -f "$dir/$name.status" ]; then
      cat "$dir/$name.log"
      echo "::error title=$name::It died without an exit status"
      return 1
    fi
    sleep 0.2
  done
  read -r status seconds <"$dir/$name.status"
  if [ "$status" -ne 0 ]; then
    echo "$name failed with exit status $status after ${seconds}s"
    cat "$dir/$name.log"
    echo "::error title=$name::Failed with exit status $status, its output is above"
    return 1
  fi
  echo "::group::$name, done in ${seconds}s"
  cat "$dir/$name.log"
  echo "::endgroup::"
}

action=${1:?start or wait}
shift
case "$action" in
start) start "$@" ;;
wait)
  failed=0
  for name in "$@"; do
    collect "$name" || failed=1
  done
  exit "$failed"
  ;;
*)
  echo "background.sh: unknown action '$action'" >&2
  exit 2
  ;;
esac
