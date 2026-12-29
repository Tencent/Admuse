#!/usr/bin/env bash
# ============================================================
# scripts/dev_server.sh · Local Development Launcher
#
# Usage:
#   ./scripts/dev_server.sh                  # Start in background on 127.0.0.1:8080
#   ./scripts/dev_server.sh --port 18081     # Custom port
#   ./scripts/dev_server.sh --stop
#   ./scripts/dev_server.sh --status
#   ./scripts/dev_server.sh --logs
# ============================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_ROOT="${ADCREATIVEBUDDY_DATA_ROOT:-$REPO_ROOT/var/dev}"
LOG_DIR="${DEV_LOG_DIR:-$DATA_ROOT/logs}"
PORT="${DEV_PORT:-8080}"
HOST="${DEV_HOST:-127.0.0.1}"
PID_FILE="$LOG_DIR/adcreativebuddy-dev-$PORT.pid"
LOG_FILE="$LOG_DIR/adcreativebuddy-dev-$PORT.log"

ACTION="start"
while [ $# -gt 0 ]; do
  case "$1" in
    --port)   PORT="$2"; PID_FILE="$LOG_DIR/adcreativebuddy-dev-$PORT.pid"; LOG_FILE="$LOG_DIR/adcreativebuddy-dev-$PORT.log"; shift 2 ;;
    --host)   HOST="$2"; shift 2 ;;
    --demo)   export ADCREATIVEBUDDY_INIT_DEMO=1; shift ;;
    --stop)   ACTION="stop"; shift ;;
    --status) ACTION="status"; shift ;;
    --logs)   ACTION="logs"; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "[WARN] Ignoring unknown arg: $1" >&2; shift ;;
  esac
done

alive() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

case "$ACTION" in
  stop)
    if alive; then
      kill "$(cat "$PID_FILE")" 2>/dev/null || true
      sleep 1
      kill -9 "$(cat "$PID_FILE")" 2>/dev/null || true
      echo "Stopped (port $PORT)"
    else
      echo "Not running (port $PORT)"
    fi
    rm -f "$PID_FILE"
    exit 0 ;;
  status)
    if alive; then
      echo "Running pid=$(cat "$PID_FILE") port=$PORT"
      curl -s -m 5 "http://127.0.0.1:$PORT/healthz" || echo "(no response)"
      echo
    else
      echo "Not running (port $PORT)"
    fi
    exit 0 ;;
  logs)
    exec tail -f "$LOG_FILE" ;;
esac

if ! alive && [ -f "$PID_FILE" ]; then rm -f "$PID_FILE"; fi
if alive; then
  echo "Already running: pid=$(cat "$PID_FILE") http://$HOST:$PORT"
  exit 0
fi

PY="${PYTHON:-$(command -v python3)}"
if [ ! -x "$PY" ]; then
  echo "[ERR] Python interpreter not found. Set PYTHON=/path/to/python3." >&2
  exit 1
fi

mkdir -p "$DATA_ROOT" "$LOG_DIR"

export SANDBOX_MODE="${SANDBOX_MODE:-local}"
export AUTH_DISABLED="${AUTH_DISABLED:-1}"
export ADCREATIVEBUDDY_DATA_ROOT="$DATA_ROOT"
export PORT
export PYTHONPATH="$REPO_ROOT"

RELOAD_ARGS=()
if [ "${DEV_RELOAD:-0}" = "1" ]; then
  RELOAD_ARGS=(--reload --reload-dir server --reload-dir config)
fi

cd "$REPO_ROOT" || exit 1
nohup "$PY" -m uvicorn server.app:app \
  --host "$HOST" --port "$PORT" \
  "${RELOAD_ARGS[@]}" \
  > "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"

for _ in $(seq 1 40); do
  sleep 0.5
  if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/healthz"; then
    echo "Started AdCreativeBuddy: http://$HOST:$PORT (pid=$(cat "$PID_FILE"))"
    echo "  DATA_ROOT : $DATA_ROOT"
    echo "  LOGS      : $LOG_FILE ($0 --logs)"
    echo "  STOP      : $0 --stop --port $PORT"
    exit 0
  fi
done

echo "[ERR] Startup timed out. Check logs: $LOG_FILE" >&2
tail -20 "$LOG_FILE" >&2 || true
exit 1
