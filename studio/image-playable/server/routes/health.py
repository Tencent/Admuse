"""Health check & runtime capability probe."""
from __future__ import annotations

import re
import threading

from fastapi import APIRouter

from server.config import (
    AGENT_KERNEL,
    DATA_ROOT,
    REPO_ROOT,
    SESSIONS_DIR,
    UPLOADS_DIR,
    ags_config,
    ags_ready,
    cos_ready,
    data_path,
    env,
    is_ags_mode,
    sandbox_mode,
)

router = APIRouter()

_VER_CACHE: dict = {"mtime": None, "data": {}}
_VER_LOCK = threading.Lock()


def _frontend_version() -> dict:
    p = REPO_ROOT / "static" / "index.html"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        mtime = None
    with _VER_LOCK:
        if _VER_CACHE["mtime"] == mtime and _VER_CACHE["data"]:
            return dict(_VER_CACHE["data"])
    version = ""
    try:
        txt = p.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"app\.js\?v=([0-9A-Za-z._-]+)", txt)
        if m:
            version = m.group(1)
    except OSError:
        pass
    data = {
        "version": version or str(int(mtime or 0)),
        "released_at": int(mtime or 0),
    }
    with _VER_LOCK:
        _VER_CACHE.update(mtime=mtime, data=data)
    return dict(data)


@router.get("/api/version")
def frontend_version() -> dict:
    return {"status": "ok", **_frontend_version()}


@router.get("/healthz")
def healthz() -> dict:
    try:
        from server.agent.codebuddy_kernel import ALLOWED_TOOLS, TOOL_DRIFT
        cb_tools = {
            "whitelist_count": len([x for x in ALLOWED_TOOLS.split(",") if x.strip()]),
            "restricted": bool(ALLOWED_TOOLS),
            "drift_checked": TOOL_DRIFT.get("checked", False),
            "not_in_whitelist": TOOL_DRIFT.get("new", []),
        }
    except Exception:
        cb_tools = {"error": "unavailable"}

    mode = sandbox_mode()
    ags_cfg = ags_config()
    try:
        from server.routes import chat as _chat_mod
        with _chat_mod._running_lock:
            active_turns = len(_chat_mod._running)
    except Exception:
        active_turns = 0

    return {
        "status": "ok",
        "active_turns": active_turns,
        "agent_kernel": AGENT_KERNEL,
        "runtime": mode,
        "sandbox_mode": mode,
        "data": {
            "root": str(DATA_ROOT) if DATA_ROOT else None,
            "sessions": str(SESSIONS_DIR),
            "workspace": env("ADCREATIVEBUDDY_WORKSPACE")
            or str(data_path("workspaces", REPO_ROOT / "var" / "workspaces")),
            "uploads": str(UPLOADS_DIR),
            "memory": env("ADCREATIVEBUDDY_MEMORY_DIR")
            or str(data_path("memory", REPO_ROOT / "var" / "memory")),
            "session_index": env("ADCREATIVEBUDDY_SESSION_INDEX_DB")
            or str(data_path("state/session_index.db", REPO_ROOT / "var" / "session_index.db")),
            "ags_transcripts": env("AGS_TRANSCRIPT_DIR")
            or str(data_path("state/ags_transcripts", REPO_ROOT / "var" / "ags_transcripts")),
        },
        "capability": {
            "cos_credentials": cos_ready(),
            "codebuddy_tools": cb_tools,
            "ags": {
                "enabled": is_ags_mode(),
                "configured": ags_ready(),
                "domain": ags_cfg["domain"] or None,
                "template": ags_cfg["template"] or None,
                "llm_proxy": ags_cfg["llm_proxy"],
                "callback_base": ags_cfg["callback_base"],
                "cli_bundle": ags_cfg["cli_bundle"] or None,
            },
        },
    }


@router.get("/api/sandboxes")
def list_ags_sandboxes() -> dict:
    """List active sandboxes (returns local mode summary when SANDBOX_MODE=local)."""
    if not is_ags_mode():
        return {"mode": "local", "count": 0, "sandboxes": []}
    from server.agent.ags_sandbox import ags_manager
    return ags_manager.usage()
