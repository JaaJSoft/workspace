#!/usr/bin/env bash
# apt-get install on a GitHub-hosted runner, reaching the Ubuntu archive
# through a mirror outside ubuntu.com when the runner cannot resolve the
# ubuntu.com hosts it is configured with:
#
#   apt_install.sh [apt-get install option...] <package>...
#
# With APT_DEBS naming a directory, the packages install from the .deb files it
# holds, without a word to the archive, and an install that had to download
# them leaves them there for the next one.
set -euo pipefail

debs=${APT_DEBS:-}
if [ -n "$debs" ] && compgen -G "$debs/*.deb" >/dev/null; then
  options=()
  for argument in "$@"; do
    case "$argument" in -*) options+=("$argument") ;; esac
  done
  # Without a source: knowing the same version from the archive, apt would
  # download it from there all the same.
  if sudo DEBIAN_FRONTEND=noninteractive apt-get \
    -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=/dev/null \
    install -y "${options[@]}" "$debs"/*.deb; then
    exit 0
  fi
  echo "::warning title=Kept packages::they no longer install on this runner, apt downloads them again"
fi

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
if [ -z "$debs" ]; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y "$@"
  exit 0
fi

# Downloaded there rather than copied from apt's own cache, which some images
# empty after every install.
rm -rf "$debs"
mkdir -p "$debs/partial"
sudo DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 \
  -o Dir::Cache::archives="$debs" -o APT::Keep-Downloaded-Packages=true install -y "$@"
sudo rm -rf "$debs/partial" "$debs/lock"
