#!/usr/bin/env bash
# Restart the Vote4Ohio Flask app.
# Usage: ./restart.sh [start|stop|restart|status]
set -euo pipefail

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Do not run with sudo. Port 8765 does not require root. Use: ./restart.sh" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PIDFILE="$ROOT/.vote4ohio.pid"
LOG="$ROOT/vote4ohio.log"
VENV_PYTHON="$ROOT/.venv/bin/python"

if [[ -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ROOT/.env"
  set +a
fi

PORT="${PORT:-8765}"
HOST="${HOST:-0.0.0.0}"

stop_app() {
  if [[ -f "$PIDFILE" ]]; then
    pid="$(cat "$PIDFILE")"
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
  fi
  fuser -k "${PORT}/tcp" 2>/dev/null || true
}

start_app() {
  if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "Missing virtualenv. Run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
  fi

  if [[ ! -f "$ROOT/.env" ]]; then
    echo "Missing .env — run: cp .env.example .env && edit MYSQL_PASSWORD" >&2
    exit 1
  fi

  if [[ -z "${MYSQL_PASSWORD:-}" ]]; then
    echo "MYSQL_PASSWORD is empty in .env" >&2
    exit 1
  fi

  export PORT HOST \
    MYSQL_HOST MYSQL_PORT MYSQL_USER MYSQL_PASSWORD MYSQL_DATABASE \
    ANALYTICS_HOSTS ANALYTICS_USERNAME ANALYTICS_PASSWORD \
    FIELD_HOSTS FIELD_USERNAME FIELD_PASSWORD \
    FIELD_MAX_RADIUS_MILES FIELD_NEARBY_DEFAULT_LIMIT FIELD_NEARBY_MAX_LIMIT \
    ASK_PUBLIC_ENABLED OLLAMA_URL OLLAMA_MODEL ASK_BETA_MAX_ROWS \
    ASK_BETA_MAX_QUESTION_LEN ASK_BETA_QUERY_TIMEOUT_MS ASK_RATE_LIMIT_PER_HOUR \
    ASK_OLLAMA_TIMEOUT_SEC

  nohup env PORT="$PORT" HOST="$HOST" \
    MYSQL_HOST="${MYSQL_HOST:-localhost}" \
    MYSQL_PORT="${MYSQL_PORT:-3306}" \
    MYSQL_USER="${MYSQL_USER:-bluewave}" \
    MYSQL_PASSWORD="$MYSQL_PASSWORD" \
    MYSQL_DATABASE="${MYSQL_DATABASE:-ohsosvoterfiles}" \
    ANALYTICS_HOSTS="${ANALYTICS_HOSTS:-}" \
    ANALYTICS_USERNAME="${ANALYTICS_USERNAME:-admin}" \
    ANALYTICS_PASSWORD="${ANALYTICS_PASSWORD:-}" \
    FIELD_HOSTS="${FIELD_HOSTS:-}" \
    FIELD_USERNAME="${FIELD_USERNAME:-field}" \
    FIELD_PASSWORD="${FIELD_PASSWORD:-}" \
    FIELD_MAX_RADIUS_MILES="${FIELD_MAX_RADIUS_MILES:-2}" \
    FIELD_NEARBY_DEFAULT_LIMIT="${FIELD_NEARBY_DEFAULT_LIMIT:-200}" \
    FIELD_NEARBY_MAX_LIMIT="${FIELD_NEARBY_MAX_LIMIT:-500}" \
    ASK_PUBLIC_ENABLED="${ASK_PUBLIC_ENABLED:-true}" \
    OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434/api/generate}" \
    OLLAMA_MODEL="${OLLAMA_MODEL:-sqlcoder:7b}" \
    ASK_BETA_MAX_ROWS="${ASK_BETA_MAX_ROWS:-50}" \
    ASK_BETA_MAX_QUESTION_LEN="${ASK_BETA_MAX_QUESTION_LEN:-1500}" \
    ASK_BETA_QUERY_TIMEOUT_MS="${ASK_BETA_QUERY_TIMEOUT_MS:-30000}" \
    ASK_RATE_LIMIT_PER_HOUR="${ASK_RATE_LIMIT_PER_HOUR:-100}" \
    ASK_OLLAMA_TIMEOUT_SEC="${ASK_OLLAMA_TIMEOUT_SEC:-120}" \
    "$VENV_PYTHON" app.py >>"$LOG" 2>&1 &
  echo $! >"$PIDFILE"

  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 0.5
    if ! kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      echo "Failed to start. See $LOG" >&2
      tail -30 "$LOG" >&2 || true
      exit 1
    fi
    if curl -sf "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then
      echo "Vote4Ohio running at http://127.0.0.1:${PORT}/ (pid $(cat "$PIDFILE"))"
      echo "Log: $LOG"
      return 0
    fi
  done

  echo "Process started but not responding on port ${PORT}. See $LOG" >&2
  tail -30 "$LOG" >&2 || true
  exit 1
}

status_app() {
  if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "running (pid $(cat "$PIDFILE"), port $PORT)"
    exit 0
  fi
  if ss -tlnp 2>/dev/null | grep -q ":${PORT} "; then
    echo "port $PORT in use (pid file missing or stale)"
    exit 0
  fi
  echo "not running"
  exit 1
}

cmd="${1:-restart}"
case "$cmd" in
  start)
    stop_app
    start_app
    ;;
  stop)
    stop_app
    echo "stopped"
    ;;
  restart)
    stop_app
    sleep 1
    start_app
    ;;
  status)
    status_app
    ;;
  *)
    echo "Usage: $0 [start|stop|restart|status]" >&2
    exit 1
    ;;
esac
