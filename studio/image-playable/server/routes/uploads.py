"""Upload API: stores uploaded files locally and optionally mirrors to COS.

Frontend posts raw file bytes to `/api/uploads?filename=<name>&session_id=<sid>`.
Files are always written to `UPLOADS_DIR/<YYYY-MM-DD>/<sid>/<object_name>`.
If Tencent Cloud COS is configured (`cos_ready()`), uploads are mirrored to COS;
otherwise (or on COS error), files are served directly from local disk via
`GET /api/uploads/files/<day>/<sid>/<filename>` (never returning HTTP 502).
"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from server.config import DATA_ROOT, REPO_ROOT, UPLOADS_DIR, cos_ready, env

logger = logging.getLogger("adcreativebuddy.uploads")

router = APIRouter()

MAX_BYTES = int(env("ADCREATIVEBUDDY_UPLOAD_MAX_BYTES", str(50 * 1024 * 1024)))
DEFAULT_PREFIX = "adcreativebuddy/uploads"


def _safe_segment(value: str, fallback: str, limit: int = 80) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("._")
    return cleaned[:limit] or fallback


def _local_upload_url(day: str, sid: str, object_name: str) -> str:
    return f"/api/uploads/files/{day}/{sid}/{object_name}"


@router.get("/uploads/files/{day}/{sid}/{filename}")
def serve_local_upload(day: str, sid: str, filename: str) -> FileResponse:
    """Serve locally stored uploaded files with strict path-traversal protection."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(status_code=400, detail="Invalid date segment")
    if "/" in sid or "\\" in sid or ".." in sid or not sid:
        raise HTTPException(status_code=400, detail="Invalid session segment")
    if "/" in filename or "\\" in filename or ".." in filename or filename.endswith(".json"):
        raise HTTPException(status_code=400, detail="Invalid filename")

    base = UPLOADS_DIR.resolve()
    target = (base / day / sid / filename).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Path traversal rejected") from exc

    if not target.is_file():
        raise HTTPException(status_code=404, detail="Uploaded file not found")

    media_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(
        str(target),
        media_type=media_type or "application/octet-stream",
        filename=target.name,
        content_disposition_type="inline",
    )


@router.get("/uploads")
def list_session_uploads(
    request: Request,
    session_id: str = Query(..., min_length=1, max_length=128),
    limit: int = Query(200, ge=1, le=500),
) -> dict:
    """List uploaded files for a session."""
    sid = _safe_segment(session_id, "anon", limit=64)
    try:
        from server.routes.chat import _sessions
        sess = _sessions.get(session_id)
    except Exception:
        sess = None
    if sess is not None:
        username = ""
        try:
            from server.routes.chat import _auth_username
            username = _auth_username(request)
        except Exception:
            username = ""
        auth_user = getattr(request.state, "user", None)
        if username and sess.user_id != username and not bool(getattr(auth_user, "is_admin", False)):
            raise HTTPException(status_code=403, detail="只能查看自己会话的上传文件")

    root = UPLOADS_DIR
    files: list[dict] = []
    seen: set[str] = set()
    try:
        metas = sorted(root.glob(f"*/{sid}/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        metas = []
    for meta_path in metas:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(meta, dict) or not meta.get("url"):
            continue
        key = str(meta.get("url"))
        if key in seen:
            continue
        seen.add(key)
        files.append({
            "name": meta.get("name") or meta_path.stem,
            "url": meta["url"],
            "size": meta.get("size") or 0,
            "content_type": meta.get("content_type") or "",
            "uploaded_at": meta.get("uploaded_at") or "",
        })
        if len(files) >= limit:
            break
    return {"ok": True, "session_id": sid, "files": files}


@router.post("/uploads")
async def upload_input_file(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=255),
    session_id: str = Query("anon", max_length=128),
) -> dict:
    """Save uploaded file locally and optionally upload to COS when configured."""
    declared = (request.headers.get("content-length") or "").strip()
    if declared:
        try:
            if int(declared) > MAX_BYTES:
                raise HTTPException(status_code=413, detail=f"文件超过上限 {MAX_BYTES} 字节")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="非法 Content-Length") from exc

    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"文件超过上限 {MAX_BYTES} 字节")

    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    sid = _safe_segment(session_id, "anon", limit=64)
    suffix = Path(filename).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        suffix = ""
    object_name = f"{now.strftime('%H%M%S')}_{uuid.uuid4().hex[:8]}{suffix}"

    local_dir = UPLOADS_DIR / day / sid
    local_dir.mkdir(parents=True, exist_ok=True)
    local_path = local_dir / object_name
    local_path.write_bytes(data)

    storage = "local"
    cos_key = ""
    url = _local_upload_url(day, sid, object_name)

    if cos_ready():
        prefix = (env("ADCREATIVEBUDDY_COS_TMP_PREFIX", DEFAULT_PREFIX) or DEFAULT_PREFIX).strip("/")
        candidate_key = f"{prefix}/{day}/{sid}/{object_name}"
        try:
            from server.tools.cos_bridge import upload_to_cos
            url = upload_to_cos(local_path, candidate_key)
            cos_key = candidate_key
            storage = "cos"
        except Exception as exc:
            logger.warning("upload.cos_fallback_local · key=%s · err=%s", candidate_key, exc)

    try:
        local_rel = str(local_path.relative_to(DATA_ROOT or REPO_ROOT))
    except ValueError:
        local_rel = str(local_path)

    meta = {
        "ok": True,
        "name": filename,
        "size": len(data),
        "content_type": (request.headers.get("content-type") or "application/octet-stream").split(";")[0],
        "file_key": cos_key,
        "url": url,
        "storage": storage,
        "local_path": local_rel,
        "session_id": sid,
        "uploaded_at": now.isoformat(timespec="seconds"),
    }
    try:
        (local_dir / f"{object_name}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        logger.warning("upload.meta_write_failed path=%s", local_path)
    logger.info("upload.ok · storage=%s sid=%s size=%d", storage, sid, len(data))
    return meta
