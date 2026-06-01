#!/usr/bin/env bash
# Run the Census batch geocoding pipeline with logs and background submit.
# Usage (from anywhere):
#   ./scripts/geocode_run.sh export
#   ./scripts/geocode_run.sh submit          # nohup; survives SSH disconnect
#   ./scripts/geocode_run.sh wait-submit     # block until submit finishes
#   ./scripts/geocode_run.sh import
#   ./scripts/geocode_run.sh status
#   ./scripts/geocode_run.sh all             # export + submit (background)
#
# Optional env:
#   GEOCODE_SUBMIT_DELAY=5    seconds between successful batch posts (default 5)
#   GEOCODE_SUBMIT_RETRIES=5    attempts per batch on transient errors
#   GEOCODE_RETRY_DELAY=30      base seconds between retries

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${ROOT}/.venv/bin/python"
LOG_DIR="${ROOT}/logs"
PID_FILE="${LOG_DIR}/geocode-submit.pid"
EXPORT_LOG="${LOG_DIR}/geocode-export.log"
SUBMIT_LOG="${LOG_DIR}/geocode-submit.log"
IMPORT_LOG="${LOG_DIR}/geocode-import.log"
DELAY="${GEOCODE_SUBMIT_DELAY:-5}"
RETRIES="${GEOCODE_SUBMIT_RETRIES:-5}"
RETRY_DELAY="${GEOCODE_RETRY_DELAY:-30}"

mkdir -p "$LOG_DIR" "${ROOT}/data/geocode_batches" "${ROOT}/data/geocode_results"

if [[ ! -x "$PYTHON" ]]; then
  echo "Missing venv: run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \?//'
  echo ""
  echo "Commands: export | submit | wait-submit | import | status | all"
}

submit_running() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid
  pid="$(cat "$PID_FILE")"
  kill -0 "$pid" 2>/dev/null
}

run_geo() {
  "$PYTHON" geocode_census.py "$@"
}

cmd_export() {
  echo "Exporting pending addresses to CSV batches (log: $EXPORT_LOG)"
  run_geo export-batches 2>&1 | tee -a "$EXPORT_LOG"
}

cmd_submit() {
  if submit_running; then
    echo "Submit already running (pid $(cat "$PID_FILE")). Log: $SUBMIT_LOG"
    echo "  tail -f $SUBMIT_LOG"
    exit 0
  fi
  echo "Starting Census submit in background (delay=${DELAY}s, log: $SUBMIT_LOG)"
  {
    echo "=== geocode submit started $(date -Is) pid=$$ ==="
    echo "delay=${DELAY}s retries=${RETRIES} retry_delay=${RETRY_DELAY}s"
  } >>"$SUBMIT_LOG"
  PYTHONUNBUFFERED=1 nohup "$PYTHON" -u geocode_census.py submit --all \
    --delay "$DELAY" --retries "$RETRIES" --retry-delay "$RETRY_DELAY" \
    >>"$SUBMIT_LOG" 2>&1 &
  echo $! >"$PID_FILE"
  echo "PID $(cat "$PID_FILE"). Monitor: tail -f $SUBMIT_LOG"
  echo "When done: ./scripts/geocode_run.sh wait-submit && ./scripts/geocode_run.sh import"
}

cmd_wait_submit() {
  if [[ ! -f "$PID_FILE" ]]; then
    echo "No submit PID file ($PID_FILE). Was submit started?" >&2
    exit 1
  fi
  local pid
  pid="$(cat "$PID_FILE")"
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "Submit process $pid already finished."
    rm -f "$PID_FILE"
    return 0
  fi
  echo "Waiting for submit (pid $pid). Log: $SUBMIT_LOG"
  while kill -0 "$pid" 2>/dev/null; do
    sleep 30
    run_geo status || true
  done
  rm -f "$PID_FILE"
  echo "Submit finished. Run: ./scripts/geocode_run.sh import"
}

cmd_import() {
  echo "Importing Census results (log: $IMPORT_LOG)"
  run_geo import --all 2>&1 | tee -a "$IMPORT_LOG"
}

cmd_status() {
  run_geo status
  echo ""
  if submit_running; then
    echo "Submit in progress: pid $(cat "$PID_FILE"), log $SUBMIT_LOG"
  elif [[ -f "$PID_FILE" ]]; then
    echo "Submit pid file present but process not running (may have finished)."
  fi
}

cmd_all() {
  cmd_export
  cmd_submit
  echo ""
  echo "Export done; submit running in background."
  echo "  tail -f $SUBMIT_LOG"
  echo "  ./scripts/geocode_run.sh wait-submit"
  echo "  ./scripts/geocode_run.sh import"
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    export) cmd_export ;;
    submit) cmd_submit ;;
    wait-submit) cmd_wait_submit ;;
    import) cmd_import ;;
    status) cmd_status ;;
    all) cmd_all ;;
    -h|--help|help|"") usage ;;
    *)
      echo "Unknown command: $cmd" >&2
      usage >&2
      exit 1
      ;;
  esac
}

main "$@"
