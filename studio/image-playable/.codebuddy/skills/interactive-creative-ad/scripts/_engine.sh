#!/usr/bin/env bash
# Shared helper: locate optional external PlayableForge engine and runtime work directory.
#
# Design principles:
#   1) Keep the skill directory read-only; write `runs/` and `logs/` to the session
#      workspace or `$ADCREATIVEBUDDY_FORGE_WORKDIR` (never inside the skill package).
#   2) Discover optional external engine exclusively via environment variables or
#      conventional relative locations — zero hardcoded machine-specific paths.
set -euo pipefail

if [ -n "${CONDA_PREFIX:-}" ] && [ -d "${CONDA_PREFIX}/bin" ]; then
  export PATH="${CONDA_PREFIX}/bin:${PATH:-}"
fi
for _sys_bin in "/usr/local/bin" "/usr/bin"; do
  if [ -d "$_sys_bin" ]; then
    case ":${PATH:-}:" in
      *":$_sys_bin:"*) ;;
      *) export PATH="${PATH:-}:$_sys_bin" ;;
    esac
  fi
done
hash -r 2>/dev/null || true

forge_candidate_ok() {
  local d="${1:-}"
  [ -n "$d" ] || return 1
  [ -d "$d" ] || return 1
  { [ -f "$d/forge/cli.py" ] || [ -f "$d/forge/__main__.py" ]; } && [ -d "$d/core" ] && return 0
  return 1
}

forge_skill_root() {
  (cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
}

forge_engine_root() {
  local c self_dir skill_root

  self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  skill_root="$(cd "$self_dir/.." && pwd)"

  # 1) Explicit environment variable override
  for c in "${ADCREATIVEBUDDY_FORGE_ENGINE:-}" "${FORGE_ENGINE:-}" "${FORGE_HOME:-}" "${FORGE_ROOT:-}"; do
    if forge_candidate_ok "$c"; then
      (cd "$c" && pwd)
      return 0
    fi
  done

  # 2) Optional bundled engine under this skill directory
  if forge_candidate_ok "$skill_root/engine"; then
    (cd "$skill_root/engine" && pwd)
    return 0
  fi

  # 3) Walk up from current directory (up to 4 levels)
  local up="$PWD" i
  for ((i = 0; i < 4; i++)); do
    if forge_candidate_ok "$up"; then
      (cd "$up" && pwd)
      return 0
    fi
    [ "$up" = "/" ] && break
    up="$(dirname "$up")"
  done

  {
    echo "[interactive-creative-ad] No external batch engine found (requires forge/ and core/)."
    echo "  Use scripts/agent_toolkit.py for standalone Agent-Driven mode, or set ADCREATIVEBUDDY_FORGE_ENGINE."
  } >&2
  return 2
}

forge_work_root() {
  local explicit="${ADCREATIVEBUDDY_FORGE_WORKDIR:-${FORGE_WORKDIR:-${ADCREATIVEBUDDY_SESSION_WORKSPACE:-}}}"
  if [ -n "$explicit" ]; then
    mkdir -p "$explicit" 2>/dev/null || true
    (cd "$explicit" && pwd)
    return 0
  fi
  local skill_root
  skill_root="$(forge_skill_root)"
  case "$PWD" in
    "$skill_root"*)
      local d="/tmp/adcreativebuddy_interactive_${USER:-$(id -u 2>/dev/null || echo 0)}"
      mkdir -p "$d" 2>/dev/null || true
      printf '%s\n' "$d"
      ;;
    *)
      printf '%s\n' "$PWD"
      ;;
  esac
}

forge_last_rid_file() {
  local work="${1:-$(forge_work_root)}"
  mkdir -p "$work/runs" 2>/dev/null || true
  printf '%s\n' "$work/runs/.last_run_id"
}

forge_prepare_runtime() {
  local skill_root bundled node_bin py
  skill_root="$(forge_skill_root)"
  bundled="$skill_root/engine/bundled"
  node_bin="$bundled/node/bin"
  if [ -x "$node_bin/node" ]; then
    case ":${PATH:-}:" in
      *":$node_bin:"*) ;;
      *) export PATH="$node_bin:$PATH" ;;
    esac
  fi
  if [ -d "$bundled/browsers" ]; then
    export PLAYWRIGHT_BROWSERS_PATH="$bundled/browsers"
  fi
  py="$bundled/py"
  if [ -d "$py" ]; then
    case ":${PYTHONPATH:-}:" in
      *":$py:"*) ;;
      *) export PYTHONPATH="$py${PYTHONPATH:+:$PYTHONPATH}" ;;
    esac
  fi
}

forge_prepare_runtime
