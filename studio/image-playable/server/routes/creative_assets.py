"""统一创意衍生（ad-creative-derive）运行进度与产物读取接口。

路由：
- GET /api/creative/runs/{run_id}/progress          前端 3 秒兜底轮询进度
- GET /api/creative/runs/{run_id}/assets/{asset_id} 白名单只读资产（成图/切图/方案 HTML/导出 JSON）

安全边界：
- run_id / asset_id 严格正则校验，拒绝路径穿越；
- asset_id 必须登记在运行目录的 assets.json；
- 解析后的真实文件路径必须落在对应 run 目录内。
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from server.auth import require_user

logger = logging.getLogger("adcreativebuddy.creative_assets")
router = APIRouter()

_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".html", ".json", ".md", ".txt"}

#: 测试钩子：置为路径后 _platform_root() 直接使用它，避免并发改 env 污染
_PLATFORM_ROOT_OVERRIDE: str | None = None


def _validate_id(value: str, what: str) -> str:
    text = str(value or "").strip()
    if not _ID_RE.match(text):
        raise HTTPException(status_code=400, detail=f"非法 {what}：{value!r}")
    return text


def _platform_root() -> Path:
    if _PLATFORM_ROOT_OVERRIDE is not None:
        return Path(_PLATFORM_ROOT_OVERRIDE)
    root = (
        os.environ.get("DR_PLATFORM_ROOT")
        or os.environ.get("DR_CREATIVE_ROOT")
        or os.environ.get("DR_HOTSPOT_ROOT")
        or ""
    ).strip()
    if root:
        return Path(root).expanduser().resolve()
    data_root = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    base = Path(data_root).expanduser().resolve() if data_root else Path("/data/tmp/act-data")
    return base / "platform"


def _run_dir(run_id: str) -> Path:
    safe_id = _validate_id(run_id, "run_id")
    target = _platform_root() / "creative_derive" / "runs" / safe_id
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"运行记录不存在：{safe_id}")
    return target.resolve()


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("creative_assets.bad_json · %s · %s", path, exc)
        return default


@router.get("/creative/runs/{run_id}/progress")
def get_run_progress(run_id: str, _user: dict = Depends(require_user)) -> JSONResponse:
    """读取运行目录 state.json，返回前端进度条所需快照。"""
    folder = _run_dir(run_id)
    state = _read_json(folder / "state.json", {}) or {}
    if not isinstance(state, dict) or not state:
        raise HTTPException(status_code=404, detail=f"运行状态缺失：{run_id}")

    total = int(state.get("total") or 0)
    done = int(state.get("done") or 0)
    failed = int(state.get("failed") or 0)
    percent = float(state.get("percent") or 0.0)
    finished = bool(state.get("finished"))

    payload = {
        "run_id": run_id,
        "output_mode": state.get("output_mode") or "",
        "stage": state.get("stage") or "",
        "stage_label": state.get("stage_label") or "",
        "total": total,
        "done": done,
        "failed": failed,
        "percent": round(max(0.0, min(100.0, percent)), 1),
        "finished": finished,
        "updated_at": state.get("updated_at") or "",
    }
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.get("/creative/runs/{run_id}/assets/{asset_id}")
def get_run_asset(run_id: str, asset_id: str, _user: dict = Depends(require_user)) -> FileResponse:
    """按 assets.json 白名单返回成图、切分九图、方案 HTML 或导出文件。"""
    folder = _run_dir(run_id)
    safe_aid = _validate_id(asset_id, "asset_id")
    assets = _read_json(folder / "assets.json", {}) or {}
    if not isinstance(assets, dict) or safe_aid not in assets:
        raise HTTPException(status_code=404, detail=f"资产不存在：{safe_aid}")

    rec = assets[safe_aid] or {}
    raw_path = str(rec.get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="资产记录缺少文件路径")

    resolved = Path(raw_path).expanduser().resolve()
    try:
        resolved.relative_to(folder)
    except ValueError as exc:
        logger.warning("creative_assets.path_escape · run=%s · %s", run_id, raw_path)
        raise HTTPException(status_code=403, detail="资产路径越界") from exc

    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="资产文件已不存在")
    if resolved.suffix.lower() not in _ALLOWED_SUFFIXES:
        raise HTTPException(status_code=403, detail=f"不支持的资产类型：{resolved.suffix}")

    return FileResponse(path=str(resolved), filename=resolved.name)
