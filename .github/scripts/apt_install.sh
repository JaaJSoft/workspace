#!/usr/bin/env bash
# apt-get install on a GitHub-hosted runner, reaching the Ubuntu archive
# through a mirror outside ubuntu.com when the runner cannot resolve the
# ubuntu.com hosts it is configured with:
#
#   apt_install.sh [apt-get install option...] <package>...
set -euo pipefail

FALLBACK_MIRROR=https://mirrors.edge.kernel.org/ubuntu/

# The runner reads the archive through the hosts listed in apt-mirrors.txt,
# all of them under ubuntu.com. When they stop resolving from the runner while
# every other host still does, apt waits out a DNS timeout per file on each of
# them in turn: the step hangs for most of an hour, then fails. Keep the hosts
# that resolve and add an official mirror outside ubuntu.com after them, which
# apt only reaches when every host before it failed - including one that
# resolved here and stops resolving a minute later.
mirrors=/etc/apt/apt-mirrors.txt
if [ -f "$mirrors" ]; then
  kept=""
  while IFS= read -r line || [ -n "$line" ]; do
    host=$(printf '%s\n' "$line" | sed -nE 's#^[a-z+]+://([^/[:space:]]+).*#\1#p')
    # A second run in the same job finds the fallback already listed.
    case "$line" in "$FALLBACK_MIRROR"*) continue ;; esac
    if [ -n "$host" ] && timeout 15 getent hosts "$host" >/dev/null; then
      kept+="$line"$'\n'
    else
      echo "::warning title=Ubuntu archive::${host:-$line} does not resolve, apt falls back on ${FALLBACK_MIRROR}"
    fi
  done < "$mirrors"
  printf '%s%s\tpriority:9\n' "$kept" "$FALLBACK_MIRROR" | sudo tee "$mirrors" >/dev/null
fi
sudo apt-get -o Acquire::Retries=3 update
sudo DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y "$@"
