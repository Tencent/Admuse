"""创作资产 API：跨会话/跨用户的图片、视频、试玩可运行产物。"""
from __future__ import annotations

import logging
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from server.agent.asset_index import get_asset_index
from server.auth import auth_disabled, require_admin, require_user

logger = logging.getLogger("adcreativebuddy.assets_api")
router = APIRouter()


def _visible_asset_owners(user: Any) -> str | tuple[str, ...]:
    me = (getattr(user, "username", "") or "").strip() or "default"
    if auth_disabled() and me == "default":
        return ("default", "demo")
    return me


@router.get("/assets")
def list_assets(
    kind: str = Query("all", description="all|image|playable|video"),
    q: str = Query("", max_length=200),
    source: str = Query("", description="platform|image_agent_chat"),
    user_name: str = Query("", max_length=128, include_in_schema=False),
    limit: int = Query(24, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include_hidden: bool = Query(False),
    user=Depends(require_user),
) -> dict[str, Any]:
    """只展示当前登录用户自己生产的资产；单用户本地模式同步展示内置 demo 样例资产。"""
    idx = get_asset_index()
    admin = bool(getattr(user, "is_admin", False))
    show_hidden = bool(include_hidden and admin)
    owners = _visible_asset_owners(user)
    assets = idx.list_assets(
        kind=kind, q=q.strip(), source=source.strip(), user_name=owners,
        limit=limit, offset=offset, include_hidden=show_hidden)
    total = idx.total(
        kind=kind, q=q.strip(), source=source.strip(), user_name=owners,
        include_hidden=show_hidden)
    counts = idx.counts(q=q.strip(), source=source.strip(),
                        user_name=owners, include_hidden=show_hidden)
    users = idx.users(q=q.strip(), source=source.strip(),
                      user_name=owners, include_hidden=show_hidden)
    return {
        "assets": assets,
        "total": total,
        "offset": offset,
        "limit": limit,
        "counts": counts,
        "users": users,
        "can_manage": admin,
    }


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str, user=Depends(require_user)) -> dict[str, Any]:
    asset = get_asset_index().get_asset(asset_id)
    owners = _visible_asset_owners(user)
    allowed = set(owners) if isinstance(owners, tuple) else {owners}
    if (asset is None or asset.get("status") == "deleted"
            or (asset.get("user_name") not in allowed
                and not bool(getattr(user, "is_admin", False)))):
        raise HTTPException(status_code=404, detail="asset not found")
    return {"asset": asset, "can_manage": bool(getattr(user, "is_admin", False))}


class AssetPatchReq(BaseModel):
    status: str | None = None
    visible: bool | None = None


@router.patch("/assets/{asset_id}")
def patch_asset(asset_id: str, req: AssetPatchReq,
                admin=Depends(require_admin)) -> dict[str, Any]:
    status = (req.status or "").strip().lower()
    if not status and req.visible is not None:
        status = "visible" if req.visible else "hidden"
    if status not in ("visible", "hidden"):
        raise HTTPException(status_code=400, detail="status 必须是 visible|hidden")
    if not get_asset_index().set_status(asset_id, status):
        raise HTTPException(status_code=404, detail="asset not found")
    return {"ok": True, "id": asset_id, "status": status}


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: str, admin=Depends(require_admin)) -> dict[str, Any]:
    if not get_asset_index().delete(asset_id):
        raise HTTPException(status_code=404, detail="asset not found")
    return {"ok": True, "id": asset_id, "status": "deleted"}


@router.post("/assets/reindex")
def reindex_assets(admin=Depends(require_admin)) -> dict[str, Any]:
    """后台重新回填平台会话 artifacts（运维修复用）。"""
    def _run() -> None:
        try:
            from server.routes import chat as chat_mod
            idx = get_asset_index()
            res = idx.backfill_sessions(chat_mod._sessions.list_all())
            idx.mark_session_backfill(str(res))
            logger.info("assets.reindex_done · %s", res)
        except Exception:
            logger.exception("assets.reindex_fail")

    threading.Thread(target=_run, daemon=True, name="assets-reindex").start()
    return {"ok": True, "started": True}
