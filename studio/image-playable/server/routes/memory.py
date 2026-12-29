"""Memory 管理 API · 对标 tcs memory-service（list/create/patch/delete + status）。

  GET    /api/memory?user_id=&slot=&status=&limit=      列 user scope 条目
  POST   /api/memory                                     新增 user 条目
  PATCH  /api/memory/{entry_id}?user_id=                 修改（value/slot/status）
  DELETE /api/memory/{entry_id}?user_id=                 删除
  GET    /api/memory/session/{sid}?slot=&status=&limit=  列 session scope 条目
  POST   /api/memory/session/{sid}                       新增 session 条目
  PATCH  /api/memory/session/{sid}/{entry_id}            修改
  DELETE /api/memory/session/{sid}/{entry_id}            删除
  GET    /api/memory/status?user_id=&session_id=         开关与计数

说明：ADCREATIVEBUDDY_MEMORY_ENABLED=0 时 writer 与注入关闭，但本 CRUD 仍可用（管理用途）。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.agent.memory import SLOTS, memory_enabled, store

logger = logging.getLogger("adcreativebuddy.memory_api")
router = APIRouter()


class MemoryCreateReq(BaseModel):
    slot: str = Field(..., description=f"记忆槽位；user 域：{SLOTS['user']}；session 域：{SLOTS['session']}")
    value: str = Field(..., min_length=1, max_length=300)
    source_quote: str = Field("", max_length=120)
    status: str = Field("candidate", description="candidate | confirmed")


class MemoryPatchReq(BaseModel):
    value: str | None = Field(None, min_length=1, max_length=300)
    slot: str | None = None
    status: str | None = Field(None, description="candidate | confirmed")


def _entries_out(scope: str, owner: str, slot: str, status: str,
                 limit: int) -> dict[str, Any]:
    items = []
    for e in store.entries(scope, owner):
        if slot and e.slot != slot:
            continue
        if status and e.status != status:
            continue
        items.append({
            "id": e.id, "scope": scope, "slot": e.slot, "value": e.value,
            "source_quote": e.source_quote, "occurrences": e.occurrences,
            "last_seen_at": e.last_seen_at, "created_at": e.created_at,
            "status": e.status,
        })
    items.sort(key=lambda x: (-x["occurrences"], -x["last_seen_at"]))
    return {"scope": scope, "owner": owner, "count": len(items),
            "entries": items[:limit]}


def _create(scope: str, owner: str, req: MemoryCreateReq) -> dict[str, Any]:
    if req.slot not in SLOTS[scope]:
        raise HTTPException(status_code=422,
                            detail=f"slot 必须是 {SLOTS[scope]} 之一：{req.slot}")
    entry = store.add(scope, owner, req.slot, req.value,
                      source_quote=req.source_quote, status=req.status)
    if entry is None:
        raise HTTPException(status_code=422, detail="value 不能为空")
    return {"ok": True, "scope": scope, "owner": owner, "entry": {
        "id": entry.id, "slot": entry.slot, "value": entry.value,
        "source_quote": entry.source_quote, "status": entry.status,
    }}


def _patch(scope: str, owner: str, entry_id: str, req: MemoryPatchReq) -> dict[str, Any]:
    if req.slot is not None and req.slot not in SLOTS[scope]:
        raise HTTPException(status_code=422,
                            detail=f"slot 必须是 {SLOTS[scope]} 之一：{req.slot}")
    entry = store.update(scope, owner, entry_id, value=req.value,
                         slot=req.slot, status=req.status)
    if entry is None:
        raise HTTPException(status_code=404, detail="memory entry not found")
    return {"ok": True, "scope": scope, "owner": owner, "entry": {
        "id": entry.id, "slot": entry.slot, "value": entry.value,
        "status": entry.status, "occurrences": entry.occurrences,
    }}


def _delete(scope: str, owner: str, entry_id: str) -> dict[str, Any]:
    if not store.delete(scope, owner, entry_id):
        raise HTTPException(status_code=404, detail="memory entry not found")
    return {"ok": True, "scope": scope, "owner": owner, "id": entry_id}


# ── user scope ────────────────────────────────────────────

@router.get("/memory")
def list_user_memory(user_id: str = Query("default"), slot: str = Query(""),
                     status: str = Query(""), limit: int = Query(50, ge=1, le=200)) -> dict:
    return _entries_out("user", user_id or "default", slot, status, limit)


@router.post("/memory")
def create_user_memory(req: MemoryCreateReq, user_id: str = Query("default")) -> dict:
    return _create("user", user_id or "default", req)


@router.patch("/memory/{entry_id}")
def patch_user_memory(entry_id: str, req: MemoryPatchReq,
                      user_id: str = Query("default")) -> dict:
    return _patch("user", user_id or "default", entry_id, req)


@router.delete("/memory/{entry_id}")
def delete_user_memory(entry_id: str, user_id: str = Query("default")) -> dict:
    return _delete("user", user_id or "default", entry_id)


# ── session scope ─────────────────────────────────────────

@router.get("/memory/session/{sid}")
def list_session_memory(sid: str, slot: str = Query(""), status: str = Query(""),
                        limit: int = Query(50, ge=1, le=200)) -> dict:
    return _entries_out("session", sid, slot, status, limit)


@router.post("/memory/session/{sid}")
def create_session_memory(sid: str, req: MemoryCreateReq) -> dict:
    return _create("session", sid, req)


@router.patch("/memory/session/{sid}/{entry_id}")
def patch_session_memory(sid: str, entry_id: str, req: MemoryPatchReq) -> dict:
    return _patch("session", sid, entry_id, req)


@router.delete("/memory/session/{sid}/{entry_id}")
def delete_session_memory(sid: str, entry_id: str) -> dict:
    return _delete("session", sid, entry_id)


# ── 状态 ──────────────────────────────────────────────────

@router.get("/memory/status")
def memory_status(user_id: str = Query("default"),
                  session_id: str = Query("")) -> dict:
    return {
        "enabled": memory_enabled(),
        "slots": {k: list(v) for k, v in SLOTS.items()},
        "user_count": len(store.entries("user", user_id or "default")),
        "session_count": len(store.entries("session", session_id)) if session_id else 0,
    }
