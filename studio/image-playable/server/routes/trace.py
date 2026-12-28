"""管理端 · 跨会话 Trace 聚合、分页与导出。"""
from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from server.agent.trace_index import get_trace_index
from server.auth import User, require_admin

router = APIRouter(prefix="/api/admin/traces", tags=["admin-trace"])


def _filters(user: str = "", skill: str = "", model: str = "", status: str = "",
             q: str = "", from_ts: float | None = None,
             to_ts: float | None = None) -> dict[str, Any]:
    return {
        "user": user, "skill": skill, "model": model, "status": status,
        "q": q, "from_ts": from_ts, "to_ts": to_ts,
    }


@router.get("/sessions")
def trace_sessions(user: str = "", skill: str = "", model: str = "",
                   status: str = "", q: str = "",
                   from_ts: float | None = None, to_ts: float | None = None,
                   limit: int = Query(50, ge=1, le=200),
                   offset: int = Query(0, ge=0),
                   sort: str = Query("last"),
                   admin: User = Depends(require_admin)) -> dict[str, Any]:
    """按会话聚合 + 分页；筛选 user/skill/model/status/q/时间范围。"""
    return get_trace_index().list_sessions(
        _filters(user, skill, model, status, q, from_ts, to_ts),
        limit=limit, offset=offset, sort=sort,
    )


@router.get("/stats")
def trace_stats(user: str = "", skill: str = "", model: str = "",
                status: str = "", q: str = "",
                from_ts: float | None = None, to_ts: float | None = None,
                admin: User = Depends(require_admin)) -> dict[str, Any]:
    return get_trace_index().stats(
        _filters(user, skill, model, status, q, from_ts, to_ts))


@router.get("/export")
def trace_export(user: str = "", skill: str = "", model: str = "",
                 status: str = "", q: str = "",
                 from_ts: float | None = None, to_ts: float | None = None,
                 fmt: str = Query("json"),
                 admin: User = Depends(require_admin)) -> Response:
    media_type, filename, body = get_trace_index().export(
        _filters(user, skill, model, status, q, from_ts, to_ts),
        fmt="csv" if fmt.lower() == "csv" else "json",
    )
    return Response(
        content=body,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/reindex")
def trace_reindex(admin: User = Depends(require_admin)) -> dict[str, Any]:
    def _run() -> None:
        try:
            from server.routes.chat import _sessions
            res = get_trace_index().backfill_sessions(_sessions.list_all(), force=True)
            import logging
            logging.getLogger("adcreativebuddy.trace").info("trace.reindex_done · %s", res)
        except Exception:
            import logging
            logging.getLogger("adcreativebuddy.trace").exception("trace.reindex_fail")

    threading.Thread(target=_run, daemon=True, name="trace-reindex").start()
    return {"ok": True, "message": "reindex started"}
