"""会话索引表（SQLite）：首页会话列表直接读 DB，点开会话再读会话 JSON。

为什么要它：会话元数据原来存在 `var/sessions/*.json`（单文件最大几十 MB、上百个），
首页列表需要每次把全部会话的 JSON 载入/扫描，在网络盘上尤其慢。
这里把「列表页要用的字段」抽成一张小表，列表接口只查表；完整消息仍然只在那一个会话被
打开时读取 JSON（内存里由 SessionManager 持有）。

写入时机：SessionManager.save()（每次 append 落盘后）、load_from_disk（启动批量重建）、
delete_session。读：GET /api/chat/sessions。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from server.config import REPO_ROOT, data_path, env

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    title        TEXT,
    message_count INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    last_activity REAL NOT NULL,
    is_public    INTEGER NOT NULL DEFAULT 0,
    auto_mode    INTEGER NOT NULL DEFAULT 0,
    llm_model    TEXT,
    image_model  TEXT,
    video_model  TEXT,
    vision_model TEXT,
    allowed_skills TEXT,
    indexed_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_sessions_user ON chat_sessions(user_id, last_activity DESC);
CREATE INDEX IF NOT EXISTS ix_chat_sessions_activity ON chat_sessions(last_activity DESC);

-- 能力市场「使用频率」计数：增量累加，不再每次扫全部会话 JSON
CREATE TABLE IF NOT EXISTS skill_usage (
    skill      TEXT PRIMARY KEY,
    uses       INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);

-- 按 session 汇总模型实际用量；模型明细和逐次调用明细保存在 JSON 字段。
CREATE TABLE IF NOT EXISTS session_usage (
    session_id              TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL DEFAULT '',
    total_input_tokens      INTEGER NOT NULL DEFAULT 0,
    total_output_tokens     INTEGER NOT NULL DEFAULT 0,
    total_cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens            INTEGER NOT NULL DEFAULT 0,
    total_cost_cny          REAL NOT NULL DEFAULT 0,
    total_cost_usd          REAL NOT NULL DEFAULT 0,
    cost_available          INTEGER NOT NULL DEFAULT 0,
    cost_complete           INTEGER NOT NULL DEFAULT 0,
    cost_unavailable_calls  INTEGER NOT NULL DEFAULT 0,
    calls                   INTEGER NOT NULL DEFAULT 0,
    model_details           TEXT NOT NULL DEFAULT '{}',
    token_details           TEXT NOT NULL DEFAULT '[]',
    updated_at              REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_session_usage_user ON session_usage(user_id, updated_at DESC);
"""


def _default_path() -> Path:
    p = env("ADCREATIVEBUDDY_SESSION_INDEX_DB")
    return Path(p) if p else data_path(
        "state/session_index.db", REPO_ROOT / "var" / "session_index.db")


class SessionIndex:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else _default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._local = threading.local()
        self._init_db()

    # ── 连接（每线程一个，WAL 下读写不互斥）──
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
        return conn

    def _init_db(self) -> None:
        try:
            with self._lock:
                self._conn().executescript(_SCHEMA)
                self._ensure_usage_columns()
        except Exception:
            logger.exception("session_index.init_fail · path=%s", self.path)

    def _ensure_usage_columns(self) -> None:
        """兼容已存在的 session_usage 表：补齐成本完整性字段。"""
        try:
            conn = self._conn()
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(session_usage)")}
            for name, decl in (
                ("total_cost_cny", "REAL NOT NULL DEFAULT 0"),
                ("cost_complete", "INTEGER NOT NULL DEFAULT 0"),
                ("cost_unavailable_calls", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in existing:
                    conn.execute(f"ALTER TABLE session_usage ADD COLUMN {name} {decl}")
            conn.commit()
        except Exception:
            logger.exception("session_index.usage_migrate_fail")

    # ── 写 ──
    def upsert(self, row: dict[str, Any]) -> None:
        try:
            with self._lock:
                conn = self._conn()
                conn.execute(
                    """INSERT INTO chat_sessions
                       (session_id, user_id, title, message_count, created_at, last_activity,
                        is_public, auto_mode, llm_model, image_model, video_model, vision_model,
                        allowed_skills, indexed_at)
                       VALUES (:session_id, :user_id, :title, :message_count, :created_at,
                               :last_activity, :is_public, :auto_mode, :llm_model, :image_model,
                               :video_model, :vision_model, :allowed_skills, :indexed_at)
                       ON CONFLICT(session_id) DO UPDATE SET
                         user_id=excluded.user_id, title=excluded.title,
                         message_count=excluded.message_count,
                         created_at=excluded.created_at, last_activity=excluded.last_activity,
                         is_public=excluded.is_public, auto_mode=excluded.auto_mode,
                         llm_model=excluded.llm_model, image_model=excluded.image_model,
                         video_model=excluded.video_model, vision_model=excluded.vision_model,
                         allowed_skills=excluded.allowed_skills, indexed_at=excluded.indexed_at""",
                    row,
                )
                conn.commit()
        except Exception:
            logger.exception("session_index.upsert_fail · sid=%s", row.get("session_id"))

    def delete(self, sid: str) -> None:
        try:
            with self._lock:
                conn = self._conn()
                conn.execute("DELETE FROM chat_sessions WHERE session_id=?", (sid,))
                conn.commit()
        except Exception:
            logger.exception("session_index.delete_fail · sid=%s", sid)

    def rebuild(self, rows: Iterable[dict[str, Any]]) -> int:
        """全量重建（启动时按磁盘会话重建；顺带清掉已删除会话的残留行）。"""
        rows = list(rows)
        try:
            with self._lock:
                conn = self._conn()
                keep = {r["session_id"] for r in rows}
                conn.executemany(
                    """INSERT INTO chat_sessions
                       (session_id, user_id, title, message_count, created_at, last_activity,
                        is_public, auto_mode, llm_model, image_model, video_model, vision_model,
                        allowed_skills, indexed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET
                         user_id=excluded.user_id, title=excluded.title,
                         message_count=excluded.message_count,
                         created_at=excluded.created_at, last_activity=excluded.last_activity,
                         is_public=excluded.is_public, auto_mode=excluded.auto_mode,
                         llm_model=excluded.llm_model, image_model=excluded.image_model,
                         video_model=excluded.video_model, vision_model=excluded.vision_model,
                         allowed_skills=excluded.allowed_skills, indexed_at=excluded.indexed_at""",
                    [(r["session_id"], r["user_id"], r["title"], r["message_count"],
                      r["created_at"], r["last_activity"], r["is_public"], r["auto_mode"],
                      r["llm_model"], r["image_model"], r["video_model"], r["vision_model"],
                      r["allowed_skills"], r["indexed_at"]) for r in rows],
                )
                if keep:
                    q = ",".join("?" * len(keep))
                    conn.execute(f"DELETE FROM chat_sessions WHERE session_id NOT IN ({q})",
                                 tuple(keep))
                else:
                    conn.execute("DELETE FROM chat_sessions")
                conn.commit()
                # 全量重建后 WAL 会很大（几 MB），顺手截断回到主库
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
            logger.info("session_index.rebuild · rows=%d", len(rows))
            return len(rows)
        except Exception:
            logger.exception("session_index.rebuild_fail")
            return 0

    # ── 读 ──
    def list_for_user(self, user_id: str, include_public: bool = True) -> list[dict[str, Any]]:
        try:
            with self._lock:
                conn = self._conn()
                if include_public:
                    cur = conn.execute(
                        """SELECT * FROM chat_sessions
                           WHERE user_id=? OR is_public=1
                           ORDER BY last_activity DESC""", (user_id,))
                else:
                    cur = conn.execute(
                        """SELECT * FROM chat_sessions WHERE user_id=?
                           ORDER BY last_activity DESC""", (user_id,))
                return [dict(r) for r in cur.fetchall()]
        except Exception:
            logger.exception("session_index.list_fail · user=%s", user_id)
            return []

    def bump_skills(self, counter: dict[str, int]) -> None:
        """按 {skill: 次数} 增量累加（每次 append 后调用，成本 O(本轮工具数)）。"""
        if not counter:
            return
        try:
            import time as _t
            now = _t.time()
            with self._lock:
                conn = self._conn()
                conn.executemany(
                    """INSERT INTO skill_usage (skill, uses, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(skill) DO UPDATE SET
                         uses = uses + excluded.uses, updated_at = excluded.updated_at""",
                    [(k, int(v), now) for k, v in counter.items() if k and v],
                )
                conn.commit()
        except Exception:
            logger.exception("session_index.bump_skills_fail")

    def rebuild_skill_usage(self, counter: dict[str, int]) -> None:
        try:
            import time as _t
            now = _t.time()
            with self._lock:
                conn = self._conn()
                conn.execute("DELETE FROM skill_usage")
                conn.executemany(
                    "INSERT INTO skill_usage (skill, uses, updated_at) VALUES (?, ?, ?)",
                    [(k, int(v), now) for k, v in counter.items() if k and v],
                )
                conn.commit()
            logger.info("session_index.rebuild_skill_usage · skills=%d", len(counter))
        except Exception:
            logger.exception("session_index.rebuild_skill_usage_fail")

    def list_skill_usage(self) -> dict[str, int]:
        try:
            with self._lock:
                cur = self._conn().execute("SELECT skill, uses FROM skill_usage")
                return {r["skill"]: int(r["uses"]) for r in cur.fetchall()}
        except Exception:
            logger.exception("session_index.list_skill_usage_fail")
            return {}

    def record_usage(self, *, session_id: str, user_id: str, kind: str,
                     model: str, usage: dict[str, Any] | None,
                     cost_usd: float | None = None, cost_source: str = "",
                     raw: dict[str, Any] | None = None,
                     call_count: int = 1) -> None:
        """记录一次模型调用的 token/费用，并增量更新 session 汇总。

        只记录 provider 明确返回的 token/费用；没有返回时值为 0 且
        cost_available=0，不根据本地单价臆造费用。token_details 保存每次
        调用的详细 JSON，model_details 按 kind+model 聚合。
        """
        import time as _t

        sid = (session_id or "").strip()
        if not sid:
            return
        uid = (user_id or "default").strip() or "default"
        kind = (kind or "llm").strip() or "llm"
        calls_delta = max(1, int(call_count or 1))
        model = (model or "").strip() or "unknown"
        usage = dict(usage) if isinstance(usage, dict) else {}

        def _int(*keys: str) -> int:
            for key in keys:
                try:
                    value = usage.get(key)
                    if value is not None and str(value).strip() != "":
                        return max(0, int(value))
                except (TypeError, ValueError):
                    continue
            return 0

        input_tokens = _int("input_tokens", "prompt_tokens")
        output_tokens = _int("output_tokens", "completion_tokens")
        cache_read = _int("cache_read_input_tokens", "cached_tokens",
                          "cache_read_tokens")
        total_tokens = _int("total_tokens") or (input_tokens + output_tokens)
        cost_available = cost_usd is not None
        try:
            cost_value = float(cost_usd) if cost_available else 0.0
        except (TypeError, ValueError):
            cost_available, cost_value = False, 0.0
        now = _t.time()
        try:
            from server.agent.model_pricing import calculate as calculate_price
            priced = calculate_price(kind, model, usage, at=now,
                                     image_count=int(usage.get("generated_images") or 1))
        except Exception:
            logger.exception("session_index.price_fail · kind=%s · model=%s", kind, model)
            priced = {"available": False, "cost_cny": None, "reason": "pricing_error"}
        price_available = bool(priced.get("available"))
        price_cny = float(priced.get("cost_cny") or 0.0) if price_available else 0.0
        event = {
            "at": now,
            "kind": kind,
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "total_tokens": total_tokens,
            "cost_cny": price_cny if price_available else None,
            "cost_usd": cost_value if cost_available else None,
            "cost_source": cost_source or ("provider" if cost_available else "unavailable"),
            "pricing": priced,
            "usage": usage,
            "calls": calls_delta,
        }
        if raw:
            # Keep only provider usage/cost-ish fields; avoid storing prompts or user data.
            keep = {k: raw[k] for k in
                    ("usage", "total_cost_usd", "cost_usd", "cost", "billing", "model",
                     "cost_cny", "pricing") if k in raw}
            if keep:
                event["raw"] = keep
        model_key = f"{kind}:{model}"
        try:
            with self._lock:
                conn = self._conn()
                row = conn.execute(
                    "SELECT * FROM session_usage WHERE session_id=?", (sid,)
                ).fetchone()
                try:
                    model_details = json.loads(row["model_details"]) if row else {}
                except Exception:
                    model_details = {}
                try:
                    token_details = json.loads(row["token_details"]) if row else []
                except Exception:
                    token_details = []
                if not isinstance(model_details, dict):
                    model_details = {}
                if not isinstance(token_details, list):
                    token_details = []
                detail = model_details.setdefault(model_key, {
                    "kind": kind, "model": model, "calls": 0,
                    "input_tokens": 0, "output_tokens": 0,
                    "cache_read_tokens": 0, "total_tokens": 0,
                    "cost_cny": 0.0, "cost_usd": 0.0,
                    "cost_available": False,
                })
                detail["calls"] = int(detail.get("calls", 0)) + calls_delta
                detail["input_tokens"] = int(detail.get("input_tokens", 0)) + input_tokens
                detail["output_tokens"] = int(detail.get("output_tokens", 0)) + output_tokens
                detail["cache_read_tokens"] = int(detail.get("cache_read_tokens", 0)) + cache_read
                detail["total_tokens"] = int(detail.get("total_tokens", 0)) + total_tokens
                if price_available:
                    detail["cost_cny"] = float(detail.get("cost_cny", 0.0)) + price_cny
                if cost_available:
                    detail["cost_usd"] = float(detail.get("cost_usd", 0.0)) + cost_value
                if price_available or cost_available:
                    detail["cost_available"] = True
                token_details.append(event)
                old_total = row["total_tokens"] if row else 0
                old_input = row["total_input_tokens"] if row else 0
                old_output = row["total_output_tokens"] if row else 0
                old_cache = row["total_cache_read_tokens"] if row else 0
                old_cost_cny = row["total_cost_cny"] if row else 0.0
                old_cost = row["total_cost_usd"] if row else 0.0
                old_calls = row["calls"] if row else 0
                old_cost_avail = row["cost_available"] if row else 0
                old_cost_complete = row["cost_complete"] if row else 0
                old_cost_missing = row["cost_unavailable_calls"] if row else 0
                new_calls = int(old_calls) + calls_delta
                new_cost_complete = 1 if (price_available and (not old_calls or old_cost_complete)) else 0
                conn.execute(
                    """INSERT INTO session_usage
                       (session_id, user_id, total_input_tokens, total_output_tokens,
                        total_cache_read_tokens, total_tokens, total_cost_cny,
                        total_cost_usd, cost_available, cost_complete,
                        cost_unavailable_calls, calls, model_details,
                        token_details, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET
                         user_id=excluded.user_id,
                         total_input_tokens=excluded.total_input_tokens,
                         total_output_tokens=excluded.total_output_tokens,
                         total_cache_read_tokens=excluded.total_cache_read_tokens,
                         total_tokens=excluded.total_tokens,
                         total_cost_cny=excluded.total_cost_cny,
                         total_cost_usd=excluded.total_cost_usd,
                         cost_available=excluded.cost_available,
                         cost_complete=excluded.cost_complete,
                         cost_unavailable_calls=excluded.cost_unavailable_calls,
                         calls=excluded.calls,
                         model_details=excluded.model_details,
                         token_details=excluded.token_details,
                         updated_at=excluded.updated_at""",
                    (sid, uid, int(old_input) + input_tokens,
                     int(old_output) + output_tokens, int(old_cache) + cache_read,
                     int(old_total) + total_tokens,
                     float(old_cost_cny) + (price_cny if price_available else 0.0),
                     float(old_cost) + (cost_value if cost_available else 0.0),
                     1 if (old_cost_avail or price_available or cost_available) else 0,
                     new_cost_complete,
                     int(old_cost_missing) + (0 if price_available else 1),
                     new_calls,
                     json.dumps(model_details, ensure_ascii=False, separators=(",", ":")),
                     json.dumps(token_details, ensure_ascii=False, separators=(",", ":")),
                     now),
                )
                conn.commit()
        except Exception:
            logger.exception("session_index.record_usage_fail · sid=%s · kind=%s · model=%s",
                             sid, kind, model)

    def reprice_usage(self) -> int:
        """按当前 model_pricing.json 重算历史 token_details 的 CNY 费用。

        只重算费用字段，不改变 token 数/模型/时间；用于接入计价配置前已记录的
        session。返回处理的 session 数。
        """
        try:
            from server.agent.model_pricing import calculate as calculate_price
        except Exception:
            logger.exception("session_index.reprice_import_fail")
            return 0
        updated = 0
        try:
            with self._lock:
                conn = self._conn()
                rows = conn.execute("SELECT * FROM session_usage").fetchall()
                for row in rows:
                    try:
                        events = json.loads(row["token_details"] or "[]")
                    except Exception:
                        events = []
                    if not isinstance(events, list) or not events:
                        continue
                    model_details: dict[str, dict[str, Any]] = {}
                    total_cost_cny = 0.0
                    unavailable = 0
                    priced = 0
                    clean_events: list[dict[str, Any]] = []
                    for event in events:
                        if not isinstance(event, dict):
                            continue
                        kind = str(event.get("kind") or "llm")
                        model = str(event.get("model") or "unknown")
                        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                        at = event.get("at")
                        try:
                            at_ts = float(at or 0)
                        except (TypeError, ValueError):
                            at_ts = 0.0
                        price = calculate_price(
                            kind, model, usage, at=at_ts,
                            image_count=int(usage.get("generated_images") or 1))
                        available = bool(price.get("available"))
                        cost_cny = float(price.get("cost_cny") or 0.0) if available else None
                        event["cost_cny"] = cost_cny
                        event["pricing"] = price
                        if available:
                            total_cost_cny += cost_cny
                            priced += 1
                        else:
                            unavailable += 1
                        clean_events.append(event)
                        detail = model_details.setdefault(f"{kind}:{model}", {
                            "kind": kind, "model": model, "calls": 0,
                            "input_tokens": 0, "output_tokens": 0,
                            "cache_read_tokens": 0, "total_tokens": 0,
                            "cost_cny": 0.0, "cost_usd": 0.0,
                            "cost_available": False,
                        })
                        detail["calls"] += 1
                        detail["input_tokens"] += int(event.get("input_tokens") or 0)
                        detail["output_tokens"] += int(event.get("output_tokens") or 0)
                        detail["cache_read_tokens"] += int(event.get("cache_read_tokens") or 0)
                        detail["total_tokens"] += int(event.get("total_tokens") or 0)
                        if available:
                            detail["cost_cny"] += cost_cny
                            detail["cost_available"] = True
                        if event.get("cost_usd") is not None:
                            try:
                                detail["cost_usd"] += float(event["cost_usd"])
                            except (TypeError, ValueError):
                                pass
                    if not clean_events:
                        continue
                    conn.execute(
                        """UPDATE session_usage SET
                             total_cost_cny=?, cost_available=?, cost_complete=?,
                             cost_unavailable_calls=?, model_details=?, token_details=?
                           WHERE session_id=?""",
                        (round(total_cost_cny, 8), 1 if priced else 0,
                         1 if priced and not unavailable else 0, unavailable,
                         json.dumps(model_details, ensure_ascii=False, separators=(",", ":")),
                         json.dumps(clean_events, ensure_ascii=False, separators=(",", ":")),
                         row["session_id"]),
                    )
                    updated += 1
                conn.commit()
            logger.info("session_index.reprice_usage · sessions=%d", updated)
            return updated
        except Exception:
            logger.exception("session_index.reprice_usage_fail")
            return 0

    def list_usage(self) -> dict[str, dict[str, Any]]:
        """管理页批量读取会话用量摘要；不返回逐次 token_details。"""
        try:
            with self._lock:
                rows = self._conn().execute(
                    """SELECT session_id, user_id, total_input_tokens,
                              total_output_tokens, total_cache_read_tokens,
                              total_tokens, total_cost_cny, total_cost_usd,
                              cost_available, cost_complete, cost_unavailable_calls,
                              calls,
                              model_details, updated_at
                       FROM session_usage"""
                ).fetchall()
            result: dict[str, dict[str, Any]] = {}
            for row in rows:
                item = dict(row)
                try:
                    item["model_details"] = json.loads(item.get("model_details") or "{}")
                except Exception:
                    item["model_details"] = {}
                result[item["session_id"]] = item
            return result
        except Exception:
            logger.exception("session_index.list_usage_fail")
            return {}

    def usage_series(self, days: int = 30, tz_offset_hours: int = 8) -> list[dict[str, Any]]:
        """按本地日期聚合 token/费用，供管理页趋势曲线使用。

        以 token_details 中每次调用的 at 为准；旧数据没有明细时退回 updated_at
        的 session 汇总。费用只累加 provider 明确返回的值。
        """
        days = max(1, min(int(days or 30), 365))
        tz = timezone(timedelta(hours=int(tz_offset_hours)))
        today = datetime.now(tz).date()
        start = today - timedelta(days=days - 1)
        buckets: dict[str, dict[str, Any]] = {}

        def bucket(day: str) -> dict[str, Any]:
            return buckets.setdefault(day, {
                "date": day, "input_tokens": 0, "output_tokens": 0,
                "cache_read_tokens": 0, "total_tokens": 0,
                "cost_cny": 0.0, "cost_usd": 0.0, "cost_complete": 0,
                "cost_unavailable_calls": 0, "calls": 0,
            })

        try:
            with self._lock:
                rows = self._conn().execute(
                    "SELECT token_details, total_input_tokens, total_output_tokens, "
                    "total_cache_read_tokens, total_tokens, total_cost_cny, "
                    "total_cost_usd, cost_available, cost_complete, "
                    "updated_at FROM session_usage"
                ).fetchall()
            for row in rows:
                events: list[dict[str, Any]] = []
                try:
                    parsed = json.loads(row["token_details"] or "[]")
                    if isinstance(parsed, list):
                        events = [e for e in parsed if isinstance(e, dict)]
                except Exception:
                    events = []
                if not events:
                    events = [{
                        "at": row["updated_at"],
                        "input_tokens": row["total_input_tokens"],
                        "output_tokens": row["total_output_tokens"],
                        "cache_read_tokens": row["total_cache_read_tokens"],
                        "total_tokens": row["total_tokens"],
                        "cost_cny": row["total_cost_cny"] if row["cost_available"] else None,
                        "cost_usd": row["total_cost_usd"] if row["cost_available"] else None,
                    }]
                for event in events:
                    try:
                        at = float(event.get("at") or 0)
                    except (TypeError, ValueError):
                        continue
                    if at <= 0:
                        continue
                    day = datetime.fromtimestamp(at, tz).date().isoformat()
                    if day < start.isoformat() or day > today.isoformat():
                        continue
                    b = bucket(day)
                    b["calls"] += 1
                    b["input_tokens"] += int(event.get("input_tokens") or 0)
                    b["output_tokens"] += int(event.get("output_tokens") or 0)
                    b["cache_read_tokens"] += int(event.get("cache_read_tokens") or 0)
                    b["total_tokens"] += int(event.get("total_tokens") or 0)
                    cost_cny = event.get("cost_cny")
                    if cost_cny is None:
                        b["cost_unavailable_calls"] += 1
                    else:
                        try:
                            b["cost_cny"] += float(cost_cny)
                        except (TypeError, ValueError):
                            b["cost_unavailable_calls"] += 1
                    cost_usd = event.get("cost_usd")
                    if cost_usd is not None:
                        try:
                            b["cost_usd"] += float(cost_usd)
                        except (TypeError, ValueError):
                            pass
            result: list[dict[str, Any]] = []
            for i in range(days - 1, -1, -1):
                day = (today - timedelta(days=i)).isoformat()
                b = buckets.get(day) or {
                    "date": day, "input_tokens": 0, "output_tokens": 0,
                    "cache_read_tokens": 0, "total_tokens": 0,
                    "cost_cny": 0.0, "cost_usd": 0.0, "cost_complete": 0,
                    "cost_unavailable_calls": 0, "calls": 0,
                }
                b["cost_complete"] = 1 if b["calls"] and not b["cost_unavailable_calls"] else 0
                b["cost_cny"] = round(float(b["cost_cny"]), 8)
                b["cost_usd"] = round(float(b["cost_usd"]), 8)
                result.append(b)
            return result
        except Exception:
            logger.exception("session_index.usage_series_fail")
            return []

    def usage_report(self, *, start_ts: float, end_ts: float,
                     granularity: str = "month",
                     tz_offset_hours: int = 8) -> dict[str, dict[str, Any]]:
        """管理端「用户消费」聚合：按用户 + 时段（月/日）汇总会话与模型用量。

        口径：
          - sessions_created：区间内新建的会话数（chat_sessions.created_at）
          - sessions_active：区间内最后活跃的会话数（last_activity，去重）
          - sessions_with_usage：区间内有模型调用事件的会话数（去重）
          - chat_requests 不在这里（来自 users.db 的 chat_send 事件，由调用方合并）
          - 每次调用的 token/费用来自 token_details[].at；旧数据没有明细时退回
            session 汇总并按 updated_at 归桶（与 usage_series 一致）
        """
        gran = "day" if str(granularity).lower() == "day" else "month"
        tz = timezone(timedelta(hours=int(tz_offset_hours)))

        def period_key(ts: float) -> str:
            d = datetime.fromtimestamp(float(ts), tz)
            return d.strftime("%Y-%m-%d") if gran == "day" else d.strftime("%Y-%m")

        def blank() -> dict[str, Any]:
            return {
                "sessions_created": 0, "sessions_active": 0,
                "sessions_with_usage": 0, "calls": 0,
                "input_tokens": 0, "output_tokens": 0,
                "cache_read_tokens": 0, "total_tokens": 0,
                "cost_cny": 0.0, "cost_usd": 0.0,
                "cost_unavailable_calls": 0,
            }

        users: dict[str, dict[str, Any]] = {}

        def user_bucket(uid: str) -> dict[str, Any]:
            return users.setdefault(uid, {
                "totals": blank(), "periods": {},
                "_created": 0,
                "_active": set(), "_usage": set(),
                "_period_active": {}, "_period_usage": {},
            })

        def add_event(bucket: dict[str, Any], event: dict[str, Any]) -> None:
            bucket["calls"] += 1
            bucket["input_tokens"] += int(event.get("input_tokens") or 0)
            bucket["output_tokens"] += int(event.get("output_tokens") or 0)
            bucket["cache_read_tokens"] += int(event.get("cache_read_tokens") or 0)
            bucket["total_tokens"] += int(event.get("total_tokens") or 0)
            cost_cny = event.get("cost_cny")
            if cost_cny is None:
                bucket["cost_unavailable_calls"] += 1
            else:
                try:
                    bucket["cost_cny"] += float(cost_cny)
                except (TypeError, ValueError):
                    bucket["cost_unavailable_calls"] += 1
            cost_usd = event.get("cost_usd")
            if cost_usd is not None:
                try:
                    bucket["cost_usd"] += float(cost_usd)
                except (TypeError, ValueError):
                    pass

        try:
            with self._lock:
                conn = self._conn()
                sessions = conn.execute(
                    "SELECT session_id, user_id, created_at, last_activity "
                    "FROM chat_sessions").fetchall()
                usage_rows = conn.execute(
                    "SELECT session_id, user_id, token_details, updated_at, "
                    "total_input_tokens, total_output_tokens, total_cache_read_tokens, "
                    "total_tokens, total_cost_cny, total_cost_usd, cost_available "
                    "FROM session_usage").fetchall()

            for row in sessions:
                uid = (row["user_id"] or "unknown").strip() or "unknown"
                u = user_bucket(uid)
                sid = row["session_id"]
                created = float(row["created_at"] or 0)
                last = float(row["last_activity"] or 0)
                if start_ts <= created < end_ts:
                    u["_created"] += 1
                    u["periods"].setdefault(period_key(created), blank())["sessions_created"] += 1
                if start_ts <= last < end_ts:
                    u["_active"].add(sid)
                    p = period_key(last)
                    u["_period_active"].setdefault(p, set()).add(sid)

            for row in usage_rows:
                uid = (row["user_id"] or "unknown").strip() or "unknown"
                u = user_bucket(uid)
                sid = row["session_id"]
                events: list[dict[str, Any]] = []
                try:
                    parsed = json.loads(row["token_details"] or "[]")
                    if isinstance(parsed, list):
                        events = [e for e in parsed if isinstance(e, dict)]
                except Exception:
                    events = []
                if not events:
                    events = [{
                        "at": row["updated_at"],
                        "input_tokens": row["total_input_tokens"],
                        "output_tokens": row["total_output_tokens"],
                        "cache_read_tokens": row["total_cache_read_tokens"],
                        "total_tokens": row["total_tokens"],
                        "cost_cny": row["total_cost_cny"] if row["cost_available"] else None,
                        "cost_usd": row["total_cost_usd"] if row["cost_available"] else None,
                    }]
                for event in events:
                    try:
                        at = float(event.get("at") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not (start_ts <= at < end_ts):
                        continue
                    p = period_key(at)
                    add_event(u["totals"], event)
                    add_event(u["periods"].setdefault(p, blank()), event)
                    u["_usage"].add(sid)
                    u["_period_usage"].setdefault(p, set()).add(sid)

            for u in users.values():
                u["totals"]["sessions_created"] = u.pop("_created")
                u["totals"]["sessions_active"] = len(u["_active"])
                u["totals"]["sessions_with_usage"] = len(u["_usage"])
                for p, ids in u.pop("_period_active").items():
                    u["periods"].setdefault(p, blank())["sessions_active"] = len(ids)
                for p, ids in u.pop("_period_usage").items():
                    u["periods"].setdefault(p, blank())["sessions_with_usage"] = len(ids)
                u.pop("_active", None)
                u.pop("_usage", None)
                for bucket in [u["totals"], *u["periods"].values()]:
                    bucket["cost_cny"] = round(float(bucket["cost_cny"]), 8)
                    bucket["cost_usd"] = round(float(bucket["cost_usd"]), 8)
                    bucket["cost_complete"] = int(
                        bool(bucket["calls"]) and not bucket["cost_unavailable_calls"])
            return users
        except Exception:
            logger.exception("session_index.usage_report_fail")
            return {}

    def get_usage(self, session_id: str) -> dict[str, Any] | None:
        """读取一个 session 的用量汇总；JSON 字段已解码。"""
        try:
            with self._lock:
                row = self._conn().execute(
                    "SELECT * FROM session_usage WHERE session_id=?", (session_id,)
                ).fetchone()
            if not row:
                return None
            result = dict(row)
            for key, default in (("model_details", "{}"), ("token_details", "[]")):
                try:
                    result[key] = json.loads(result.get(key) or default)
                except Exception:
                    result[key] = {} if key == "model_details" else []
            return result
        except Exception:
            logger.exception("session_index.get_usage_fail · sid=%s", session_id)
            return None

    def count(self) -> int:
        try:
            with self._lock:
                return int(self._conn().execute(
                    "SELECT COUNT(*) AS c FROM chat_sessions").fetchone()["c"])
        except Exception:
            return 0


_INDEX: SessionIndex | None = None
_INDEX_LOCK = threading.Lock()


def get_index() -> SessionIndex:
    global _INDEX
    if _INDEX is None:
        with _INDEX_LOCK:
            if _INDEX is None:
                _INDEX = SessionIndex()
    return _INDEX


def row_of(session: Any) -> dict[str, Any]:
    """从 Session 对象抽一行索引（列表页需要的字段）。"""
    import time as _t
    msgs = getattr(session, "messages", []) or []
    user_msgs = [m for m in msgs if getattr(m, "role", "") == "user"]
    visible = [m for m in msgs if getattr(m, "role", "") in ("user", "assistant")]
    title = getattr(session, "title", "") or (
        (getattr(user_msgs[0], "text", "") or "")[:40] if user_msgs else "(未开始)")
    return {
        "session_id": session.id,
        "user_id": getattr(session, "user_id", "default") or "default",
        "title": title,
        "message_count": len(visible),
        "created_at": float(getattr(session, "created_at", 0) or 0),
        "last_activity": float(getattr(session, "last_activity", 0) or 0),
        "is_public": 1 if getattr(session, "is_public", False) else 0,
        "auto_mode": 1 if getattr(session, "auto_mode", False) else 0,
        "llm_model": getattr(session, "preferred_llm_model", "") or "",
        "image_model": getattr(session, "preferred_image_model", "") or "",
        "video_model": getattr(session, "preferred_video_model", "") or "",
        "vision_model": getattr(session, "preferred_vision_model", "") or "",
        "allowed_skills": json.dumps(list(getattr(session, "allowed_skills", []) or []),
                                    ensure_ascii=False),
        "indexed_at": _t.time(),
    }
