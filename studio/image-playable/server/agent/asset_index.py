"""创作资产索引（跨会话、跨用户的图片/视频/试玩产物）。

SQLite 落在 `$ADCREATIVEBUDDY_DATA_ROOT/state/assets.db`。写入点：
  - 实时：`chat._persist_reply` 把 artifacts 挂到 assistant 消息后调用 `record_message`；
  - 回填：启动后台 `backfill_sessions()` 扫描现有会话 JSON（只跑一次）；
  - 导入：`scripts/import_assets.py` 写入源项目 image_agent_chat 的历史图片资产。

去重键 `source_key` + 确定性 id，保证重复导入/回填不会产生重复卡片；
管理员隐藏/删除使用软状态（hidden/deleted），后续回填不会复活。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from server.config import REPO_ROOT, data_path, env

logger = logging.getLogger("adcreativebuddy.assets")

_FEED_KINDS = ("image", "nine_grid", "playable", "video")
_DEFAULT_TITLES = {
    "image": "图片产物",
    "nine_grid": "九图产物",
    "playable": "试玩 HTML",
    "video": "视频产物",
    "archive": "文件包",
    "markdown": "Markdown 文档",
}


def _default_path() -> Path:
    custom = env("ADCREATIVEBUDDY_ASSET_INDEX_DB")
    path = Path(custom) if custom else data_path(
        "state/assets.db", REPO_ROOT / "var" / "assets.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _safe_url(url: Any) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(("http://", "https://", "/api/")):
        return s
    return ""


def _content_hash(artifact: dict[str, Any]) -> str:
    h = str((artifact or {}).get("content_sha256") or "").strip().lower()
    return h if len(h) == 64 and all(c in "0123456789abcdef" for c in h) else ""


def _basename(path: Any) -> str:
    s = str(path or "").strip()
    if not s:
        return ""
    return os.path.basename(s.rstrip("/"))


def cos_key_from_url(url: Any) -> str:
    """只识别本平台 COS 桶的 URL，返回对象 key；外部 CDN 返回空。"""
    s = str(url or "").strip()
    if not s.startswith(("http://", "https://")):
        return ""
    try:
        p = urlparse(s)
        bucket = env("COS_BUCKET") or ""
        host = (p.netloc or "").lower()
        if bucket.lower() in host or host.startswith("cos."):
            return p.path.lstrip("/")
    except Exception:
        pass
    return ""


class AssetIndex:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else _default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        self._init_schema()

    # ── SQLite ──────────────────────────────────────────────
    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.path), timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=10000")
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        try:
            with self._write_lock:
                conn = self._conn()
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS assets (
                        id           TEXT PRIMARY KEY,
                        source       TEXT NOT NULL,
                        source_key   TEXT NOT NULL UNIQUE,
                        kind         TEXT NOT NULL,
                        media_type   TEXT NOT NULL,
                        title        TEXT NOT NULL DEFAULT '',
                        url          TEXT NOT NULL,
                        thumb_url    TEXT NOT NULL DEFAULT '',
                        user_id      TEXT NOT NULL DEFAULT '',
                        user_name    TEXT NOT NULL DEFAULT '',
                        session_id   TEXT NOT NULL DEFAULT '',
                        message_idx  INTEGER,
                        skill        TEXT NOT NULL DEFAULT '',
                        created_at   REAL NOT NULL,
                        updated_at   REAL NOT NULL,
                        status       TEXT NOT NULL DEFAULT 'visible',
                        cos_key      TEXT NOT NULL DEFAULT '',
                        cos_url      TEXT NOT NULL DEFAULT '',
                        meta_json    TEXT NOT NULL DEFAULT '{}'
                    );
                    CREATE INDEX IF NOT EXISTS ix_assets_feed
                        ON assets(status, kind, created_at DESC);
                    CREATE INDEX IF NOT EXISTS ix_assets_user
                        ON assets(user_name, created_at DESC);
                    CREATE INDEX IF NOT EXISTS ix_assets_source
                        ON assets(source, created_at DESC);
                    CREATE INDEX IF NOT EXISTS ix_assets_session
                        ON assets(session_id);
                    CREATE TABLE IF NOT EXISTS asset_sync_state (
                        key        TEXT PRIMARY KEY,
                        value      TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    """
                )
                # 旧库迁移：补 COS 地址列
                cols = {r[1] for r in conn.execute("PRAGMA table_info(assets)")}
                for col in ("cos_key", "cos_url"):
                    if col not in cols:
                        conn.execute(
                            f"ALTER TABLE assets ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                conn.commit()
        except Exception:
            logger.exception("assets.init_fail · path=%s", self.path)

    @staticmethod
    def make_id(source_key: str) -> str:
        return "asset_" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:24]

    # ── 归一化 ──────────────────────────────────────────────
    def _normalize_artifact(self, session: Any, message: Any,
                            artifact: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(artifact, dict):
            return None
        atype = str(artifact.get("type") or "").strip().lower()
        kind = {
            "image": "image",
            "video": "video",
            "html": "playable",
            "nine_grid": "nine_grid",
            "archive": "archive",
            "markdown": "markdown",
        }.get(atype)
        if not kind:
            return None

        meta = dict(artifact)
        sid = str(getattr(session, "id", "") or "")
        msg_idx = getattr(message, "idx", None)
        created = float(getattr(message, "created_at", 0) or 0) or time.time()

        if kind == "nine_grid":
            rows = artifact.get("rows") or []
            cells: list[dict[str, Any]] = []
            first_url = ""
            first_cos_url = ""
            first_cos_key = ""
            for row in rows:
                if not isinstance(row, (list, tuple)):
                    continue
                for cell in row:
                    if not isinstance(cell, dict):
                        continue
                    url = _safe_url(cell.get("url"))
                    item = dict(cell)
                    item["url"] = url
                    ckey = str(cell.get("cos_key") or "").strip() or cos_key_from_url(url)
                    item["cos_key"] = ckey
                    item["cos_url"] = url if ckey else ""
                    cells.append(item)
                    if not first_url and url and cell.get("status") in (None, "", "ready", "ok"):
                        first_url = url
                    if not first_cos_url and ckey and url:
                        first_cos_url, first_cos_key = url, ckey
            if not first_url:
                first_url = next((c["url"] for c in cells if c.get("url")), "")
            if not first_url:
                return None
            display_id = str(artifact.get("display_id") or "").strip()
            if not display_id:
                display_id = hashlib.sha1(
                    "\n".join(c["url"] for c in cells if c.get("url")).encode()
                ).hexdigest()[:16]
            meta["cells"] = cells
            meta["display_id"] = display_id
            meta["ready_count"] = sum(1 for c in cells if c.get("url"))
            source_key = f"platform:nine_grid:{sid}:{display_id}"
            url = first_url
            thumb = first_url
            cos_key = first_cos_key
            cos_url = first_cos_url
        else:
            url = _safe_url(
                artifact.get("url") or artifact.get("html_url")
                or artifact.get("video_url") or artifact.get("image_url"))
            if not url:
                return None
            content_hash = _content_hash(artifact)
            source_key = (f"platform:sha256:{content_hash}" if content_hash
                          else f"platform:url:{url}")
            thumb = url if kind in ("image", "video") else ""
            cos_key = str(artifact.get("cos_key") or "").strip() or cos_key_from_url(url)
            cos_url = url if cos_key else ""
            # playable 优先使用 open_result_view 的 COS 镜像地址
            mirror = _safe_url(artifact.get("mirror_url"))
            if kind == "playable" and mirror:
                mkey = cos_key_from_url(mirror)
                if mkey:
                    cos_key, cos_url = mkey, mirror

        title = str(artifact.get("title") or "").strip()
        if not title:
            title = _basename(artifact.get("path")) or _DEFAULT_TITLES.get(kind, "产物")
        skill = str(artifact.get("skill") or "").strip()
        if not skill:
            skill = str(artifact.get("source_tool") or "").strip()
        if not skill:
            allowed = list(getattr(session, "allowed_skills", []) or [])
            skill = str(allowed[0]) if allowed else ""

        return {
            "id": self.make_id(source_key),
            "source": "platform",
            "source_key": source_key,
            "kind": kind,
            "media_type": {"image": "image", "nine_grid": "image",
                           "video": "video", "playable": "html"}.get(kind, "file"),
            "title": title[:240],
            "url": url,
            "thumb_url": thumb,
            "user_id": str(getattr(session, "user_id", "") or ""),
            "user_name": str(getattr(session, "user_id", "") or ""),
            "session_id": sid,
            "message_idx": msg_idx,
            "skill": skill,
            "created_at": created,
            "updated_at": time.time(),
            "status": "visible",
            "cos_key": cos_key,
            "cos_url": cos_url,
            "meta_json": json.dumps(meta, ensure_ascii=False, default=str),
        }

    # ── 写入 ────────────────────────────────────────────────
    def insert_assets(self, rows: Iterable[dict[str, Any]], *, mode: str = "ignore") -> int:
        """mode=ignore：回填/导入，冲突不更新（保留管理员状态）；
        mode=update：实时记录，冲突时更新可见行的元数据。"""
        rows = [r for r in rows if r]
        if not rows:
            return 0
        sql_update = """
            INSERT INTO assets (
                id, source, source_key, kind, media_type, title, url, thumb_url,
                user_id, user_name, session_id, message_idx, skill,
                created_at, updated_at, status, cos_key, cos_url, meta_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title, url=excluded.url, thumb_url=excluded.thumb_url,
                skill=excluded.skill,
                cos_key=CASE WHEN excluded.cos_key!='' THEN excluded.cos_key ELSE assets.cos_key END,
                cos_url=CASE WHEN excluded.cos_url!='' THEN excluded.cos_url ELSE assets.cos_url END,
                meta_json=excluded.meta_json,
                updated_at=excluded.updated_at
            WHERE assets.status='visible'
        """
        sql_ignore = """
            INSERT OR IGNORE INTO assets (
                id, source, source_key, kind, media_type, title, url, thumb_url,
                user_id, user_name, session_id, message_idx, skill,
                created_at, updated_at, status, cos_key, cos_url, meta_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
        sql = sql_ignore if mode == "ignore" else sql_update
        n = 0
        try:
            with self._write_lock:
                conn = self._conn()
                for r in rows:
                    params = (
                        r["id"], r["source"], r["source_key"], r["kind"],
                        r["media_type"], r["title"], r["url"], r["thumb_url"],
                        r["user_id"], r["user_name"], r["session_id"],
                        r.get("message_idx"), r["skill"], r["created_at"],
                        r["updated_at"], r["status"],
                        r.get("cos_key") or "", r.get("cos_url") or "",
                        r["meta_json"],
                    )
                    cur = conn.execute(sql, params)
                    n += cur.rowcount if cur.rowcount > 0 else 0
                conn.commit()
        except Exception:
            logger.exception("assets.insert_fail · n=%d", len(rows))
        return n

    def record_message(self, session: Any, message: Any) -> int:
        rows = []
        for artifact in (getattr(message, "artifacts", None) or []):
            row = self._normalize_artifact(session, message, artifact)
            if row:
                rows.append(row)
        return self.insert_assets(rows, mode="update")

    def backfill_sessions(self, sessions: Iterable[Any], *, dry_run: bool = False) -> dict[str, int]:
        scanned_sessions = scanned_messages = found = 0
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for session in sessions:
            scanned_sessions += 1
            for message in (getattr(session, "messages", None) or []):
                if getattr(message, "role", "") != "assistant":
                    continue
                if not getattr(message, "artifacts", None):
                    continue
                scanned_messages += 1
                for artifact in message.artifacts:
                    row = self._normalize_artifact(session, message, artifact)
                    if not row or row["id"] in seen:
                        continue
                    seen.add(row["id"])
                    rows.append(row)
        found = len(rows)
        inserted = 0 if dry_run else self.insert_assets(rows, mode="ignore")
        return {
            "scanned_sessions": scanned_sessions,
            "scanned_messages": scanned_messages,
            "assets": found,
            "inserted": inserted,
        }

    # ── 查询 ────────────────────────────────────────────────
    def _where(self, kind: str, q: str, source: str, user_name: str | tuple[str, ...] | list[str],
               include_hidden: bool) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if include_hidden:
            clauses.append("status != 'deleted'")
        else:
            clauses.append("status = 'visible'")
        k = (kind or "all").lower()
        if k == "image":
            clauses.append("kind IN ('image','nine_grid')")
        elif k == "playable":
            clauses.append("kind = 'playable'")
        elif k == "video":
            clauses.append("kind = 'video'")
        else:
            clauses.append("kind IN ('image','nine_grid','playable','video')")
        if q:
            like = f"%{q}%"
            clauses.append("(title LIKE ? OR user_name LIKE ? OR meta_json LIKE ?)")
            params.extend([like, like, like])
        if source:
            clauses.append("source = ?")
            params.append(source)
        if user_name:
            if isinstance(user_name, (list, tuple, set)):
                names = [str(n).strip() for n in user_name if str(n).strip()]
                if names:
                    placeholders = ",".join("?" for _ in names)
                    clauses.append(f"user_name IN ({placeholders})")
                    params.extend(names)
            else:
                clauses.append("user_name = ?")
                params.append(user_name)
        return " AND ".join(clauses), params

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
            d.pop("meta_json", None)
        return d

    def list_assets(self, *, kind: str = "all", q: str = "", source: str = "",
                    user_name: str = "", limit: int = 24, offset: int = 0,
                    include_hidden: bool = False) -> list[dict[str, Any]]:
        where, params = self._where(kind, q, source, user_name, include_hidden)
        limit = max(1, min(int(limit or 24), 100))
        offset = max(0, int(offset or 0))
        sql = (f"SELECT * FROM assets WHERE {where} "
               "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?")
        try:
            rows = self._conn().execute(sql, [*params, limit, offset]).fetchall()
            return [self._row_to_dict(r) for r in rows]
        except Exception:
            logger.exception("assets.list_fail")
            return []

    def total(self, *, kind: str = "all", q: str = "", source: str = "",
              user_name: str = "", include_hidden: bool = False) -> int:
        where, params = self._where(kind, q, source, user_name, include_hidden)
        try:
            return int(self._conn().execute(
                f"SELECT COUNT(*) FROM assets WHERE {where}", params).fetchone()[0])
        except Exception:
            logger.exception("assets.count_fail")
            return 0

    def counts(self, *, q: str = "", source: str = "", user_name: str = "",
               include_hidden: bool = False) -> dict[str, int]:
        base_where, params = self._where("all", q, source, user_name, include_hidden)
        out = {"all": 0, "image": 0, "playable": 0, "video": 0}
        try:
            rows = self._conn().execute(
                f"SELECT kind, COUNT(*) AS n FROM assets WHERE {base_where} "
                "GROUP BY kind", params).fetchall()
            for r in rows:
                n = int(r["n"])
                out["all"] += n
                if r["kind"] in ("image", "nine_grid"):
                    out["image"] += n
                elif r["kind"] == "playable":
                    out["playable"] += n
                elif r["kind"] == "video":
                    out["video"] += n
            return out
        except Exception:
            logger.exception("assets.counts_fail")
            return out

    def users(self, *, q: str = "", source: str = "", user_name: str = "",
              include_hidden: bool = False) -> list[dict[str, Any]]:
        base_where, params = self._where("all", q, source, user_name, include_hidden)
        try:
            rows = self._conn().execute(
                f"SELECT user_name, COUNT(*) AS n FROM assets WHERE {base_where} "
                "GROUP BY user_name ORDER BY n DESC, user_name LIMIT 50", params).fetchall()
            return [{"user_name": r["user_name"] or "unknown", "count": int(r["n"])}
                    for r in rows]
        except Exception:
            logger.exception("assets.users_fail")
            return []

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        try:
            row = self._conn().execute(
                "SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
            return self._row_to_dict(row) if row else None
        except Exception:
            logger.exception("assets.get_fail · id=%s", asset_id)
            return None

    # ── 管理 ────────────────────────────────────────────────
    def set_status(self, asset_id: str, status: str) -> bool:
        if status not in ("visible", "hidden"):
            return False
        try:
            with self._write_lock:
                conn = self._conn()
                cur = conn.execute(
                    "UPDATE assets SET status=?, updated_at=? WHERE id=?",
                    (status, time.time(), asset_id))
                conn.commit()
                return cur.rowcount > 0
        except Exception:
            logger.exception("assets.set_status_fail · id=%s", asset_id)
            return False

    def delete(self, asset_id: str) -> bool:
        try:
            with self._write_lock:
                conn = self._conn()
                cur = conn.execute(
                    "UPDATE assets SET status='deleted', updated_at=? WHERE id=?",
                    (time.time(), asset_id))
                conn.commit()
                return cur.rowcount > 0
        except Exception:
            logger.exception("assets.delete_fail · id=%s", asset_id)
            return False

    # ── 回填状态 ────────────────────────────────────────────
    def _state_get(self, key: str) -> str:
        try:
            row = self._conn().execute(
                "SELECT value FROM asset_sync_state WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else ""
        except Exception:
            return ""

    def _state_set(self, key: str, value: str) -> None:
        try:
            with self._write_lock:
                conn = self._conn()
                conn.execute(
                    "INSERT INTO asset_sync_state(key,value,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (key, value, time.time()))
                conn.commit()
        except Exception:
            logger.exception("assets.sync_state_fail · key=%s", key)

    def needs_session_backfill(self) -> bool:
        if env("ADCREATIVEBUDDY_DISABLE_ASSET_BACKFILL").strip().lower() in (
                "1", "true", "yes", "on"):
            return False
        return not self._state_get("sessions_backfill")

    def mark_session_backfill(self, detail: str = "") -> None:
        self._state_set("sessions_backfill", detail or str(int(time.time())))


_index: AssetIndex | None = None
_index_lock = threading.Lock()


def get_asset_index() -> AssetIndex:
    global _index
    if _index is None:
        with _index_lock:
            if _index is None:
                _index = AssetIndex()
    return _index
