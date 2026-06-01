#!/usr/bin/env bash
# Stop a running build-voter-geo and clear the lock file.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOCK="$ROOT/logs/voter_geo_build.pid"

echo "Python build processes:"
pgrep -af "geocode_census.py build-voter-geo" || echo "  (none)"

if [[ -f "$LOCK" ]]; then
  pid="$(cat "$LOCK")"
  echo "Lock file pid: $pid"
  if kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    sleep 2
    kill -9 "$pid" 2>/dev/null || true
    echo "Killed $pid"
  fi
  rm -f "$LOCK"
fi

echo "If MySQL still hangs, as root run:"
echo "  mysql -e \"SHOW PROCESSLIST;\"  # then  KILL <Id>;  for stuck voter_geo queries"
