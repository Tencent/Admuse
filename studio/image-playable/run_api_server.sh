#!/usr/bin/env bash
# ============================================================
# AdCreativeBuddy · FastAPI Launcher (local or AGS/E2B mode)
#
# Usage:
#   ./run_api_server.sh                  # Default: SANDBOX_MODE=local, 127.0.0.1:8080
#   ./run_api_server.sh --demo           # Initialize sanitized demo data on first boot
#   ./run_api_server.sh 9092             # Custom port
#   ./run_api_server.sh 8080 127.0.0.1   # Localhost only
#   SANDBOX_MODE=ags ./run_api_server.sh # Remote E2B / Tencent Cloud AGS sandbox
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Load repo-root .env for variables not already set in the environment
if [ -f "$SCRIPT_DIR/.env" ]; then
  while IFS='=' read -r _k _v || [ -n "$_k" ]; do
    _k_trim="$(echo "$_k" | xargs)"
    case "$_k_trim" in
      ""|\#*) continue ;;
    esac
    if [[ "$_k_trim" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
      _v="${_v%$'\r'}"
      _v="${_v#\'}"; _v="${_v%\'}"
      _v="${_v#\"}"; _v="${_v%\"}"
      if [ -z "${!_k_trim:-}" ] && [ -n "$_v" ]; then
        export "$_k_trim=$_v"
      fi
    fi
  done < "$SCRIPT_DIR/.env"
fi

POSITIONAL=()
while [ $# -gt 0 ]; do
  case "$1" in
    --demo)
      export ADCREATIVEBUDDY_INIT_DEMO=1
      shift
      ;;
    -h|--help)
      sed -n '2,11p' "$0"
      exit 0
      ;;
    *)
      POSITIONAL+=("$1")
      shift
      ;;
  esac
done

PORT="${POSITIONAL[0]:-${PORT:-8080}}"
HOST="${POSITIONAL[1]:-${HOST:-127.0.0.1}}"
export PORT
export SANDBOX_MODE="${SANDBOX_MODE:-local}"
export AUTH_DISABLED="${AUTH_DISABLED:-1}"
export ADCREATIVEBUDDY_DATA_ROOT="${ADCREATIVEBUDDY_DATA_ROOT:-$SCRIPT_DIR/var}"
export ADCREATIVEBUDDY_INIT_DEMO="${ADCREATIVEBUDDY_INIT_DEMO:-0}"

PYTHON="${PYTHON:-$(command -v python3)}"
if [ ! -x "$PYTHON" ]; then
  echo "[FATAL] python3 not found. Set PYTHON=/path/to/python3." >&2
  exit 2
fi

mkdir -p "$ADCREATIVEBUDDY_DATA_ROOT"/{sessions,workspaces,uploads,memory,state}

case "${ADCREATIVEBUDDY_INIT_DEMO,,}" in
  1|true|yes|on)
    if [ ! -s "$ADCREATIVEBUDDY_DATA_ROOT/state/session_index.db" ]; then
      echo "[demo] Initializing sanitized demo data into $ADCREATIVEBUDDY_DATA_ROOT ..."
      "$PYTHON" "$SCRIPT_DIR/scripts/init_demo_data.py" --data-root "$ADCREATIVEBUDDY_DATA_ROOT"
    fi
    ;;
esac

if [ "$SANDBOX_MODE" = "ags" ]; then
  if ! (cd "$SCRIPT_DIR" && "$PYTHON" -c 'from server.config import require_ags_config; require_ags_config()'); then
    echo "[FATAL] SANDBOX_MODE=ags requires E2B_API_KEY and E2B_TEMPLATE." >&2
    exit 2
  fi
fi

have_tokenhub="no"; [ -n "${TOKENHUB_API_KEY:-}" ] && have_tokenhub="yes"
have_openai="no";   [ -n "${OPENAI_API_KEY:-}" ] && have_openai="yes"
have_cos="no";      [ -n "${COS_SECRET_ID:-}" ] && [ -n "${COS_SECRET_KEY:-}" ] && [ -n "${COS_BUCKET:-}" ] && have_cos="yes"
active_endpoint="${TOKENHUB_BASE_URL:-https://tokenhub.tencentmaas.com/v1}"
if [ "$have_tokenhub" = "no" ] && [ "$have_openai" = "yes" ]; then
  active_endpoint="${OPENAI_BASE_URL:-https://api.openai.com/v1}"
fi

cat <<EOF
============================================================
AdCreativeBuddy
  URL           : http://$HOST:$PORT/
  Health        : http://$HOST:$PORT/healthz
  SANDBOX_MODE  : $SANDBOX_MODE
  AUTH_DISABLED : $AUTH_DISABLED
  INIT_DEMO     : $ADCREATIVEBUDDY_INIT_DEMO
  DATA_ROOT     : $ADCREATIVEBUDDY_DATA_ROOT
  TOKENHUB_KEY  : $have_tokenhub ($active_endpoint)
  OPENAI_KEY    : $have_openai
  COS_STORAGE   : $have_cos
============================================================
EOF

cd "$SCRIPT_DIR"
exec "$PYTHON" -m uvicorn server.app:app --host "$HOST" --port "$PORT" --log-level info
