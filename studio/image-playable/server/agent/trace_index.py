"""会话运行追踪索引（独立 SQLite）。

为什么单独一张库：
  - session JSON 是回放/调试的原始数据，体积随事件增长，不适合跨会话聚合；
  - session_usage 只保存 token/费用汇总，没有 TTFT、工具耗时、逐次 LLM 调用；
  - 这里把每个用户 turn 的耗时指标抽成小表，管理端列表、筛选、分页、
    P50/P90/P99、Top 慢会话和导出都走索引，不再扫全部 session JSON。

数据源：
  - 新 turn：chat.py::_persist_reply 落盘后实时 record_message；
  - 历史会话：启动后台 backfill_sessions，或 POST /api/admin/traces/reindex。
"""
from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from server.config import REPO_ROOT, data_path, env

logger = logging.getLogger("adcreativebuddy.trace")

_TZ = timezone(timedelta(hours=8))
_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    turn_id             TEXT PRIMARY KEY,
    session_id          TEXT NOT NULL,
    user_id             TEXT NOT NULL DEFAULT '',
    turn_index          INTEGER NOT NULL DEFAULT 0,
    user_message_idx    INTEGER,
    assistant_message_idx INTEGER,
    started_at          REAL NOT NULL DEFAULT 0,
    ended_at            REAL NOT NULL DEFAULT 0,
    elapsed_ms          INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL DEFAULT 'ok',
    model               TEXT NOT NULL DEFAULT '',
    route               TEXT NOT NULL DEFAULT '',
    skill               TEXT NOT NULL DEFAULT '',
    title               TEXT NOT NULL DEFAULT '',
    user_text           TEXT NOT NULL DEFAULT '',
    tool_count          INTEGER NOT NULL DEFAULT 0,
    llm_calls           INTEGER NOT NULL DEFAULT 0,
    tool_wall_ms        INTEGER NOT NULL DEFAULT 0,
    tool_ms             INTEGER NOT NULL DEFAULT 0,
    wait_user_ms        INTEGER NOT NULL DEFAULT 0,
    llm_call_ms         INTEGER NOT NULL DEFAULT 0,
    llm_ttft_ms         INTEGER NOT NULL DEFAULT 0,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    media_input_tokens  INTEGER NOT NULL DEFAULT 0,
    media_output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd            REAL NOT NULL DEFAULT 0,
    error               TEXT NOT NULL DEFAULT '',
    updated_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_turns_session ON turns(session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_started ON turns(started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_user ON turns(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_model ON turns(model, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_skill ON turns(skill, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_elapsed ON turns(elapsed_ms DESC);

CREATE TABLE IF NOT EXISTS llm_calls (
    turn_id           TEXT NOT NULL,
    session_id        TEXT NOT NULL,
    seq               INTEGER NOT NULL DEFAULT 0,
    model             TEXT NOT NULL DEFAULT '',
    started_at        REAL NOT NULL DEFAULT 0,
    ttft_ms           INTEGER NOT NULL DEFAULT 0,
    duration_ms       INTEGER NOT NULL DEFAULT 0,
    generation_ms     INTEGER NOT NULL DEFAULT 0,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    tok_per_s         REAL NOT NULL DEFAULT 0,
    rate_unit         TEXT NOT NULL DEFAULT 'tok/s',
    status            TEXT NOT NULL DEFAULT 'ok',
    finish_reason     TEXT NOT NULL DEFAULT '',
    http_status       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (turn_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_llm_turn ON llm_calls(turn_id);
CREATE INDEX IF NOT EXISTS ix_llm_model ON llm_calls(model, started_at DESC);

CREATE TABLE IF NOT EXISTS tool_calls (
    turn_id      TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    seq          INTEGER NOT NULL DEFAULT 0,
    tool         TEXT NOT NULL DEFAULT '',
    command      TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    started_at   REAL NOT NULL DEFAULT 0,
    ended_at     REAL NOT NULL DEFAULT 0,
    duration_ms  INTEGER NOT NULL DEFAULT 0,
    exec_ms      INTEGER,
    queue_ms     INTEGER,
    batch_size   INTEGER NOT NULL DEFAULT 1,
    ok           INTEGER,
    timed_out    INTEGER NOT NULL DEFAULT 0,
    exit_code    INTEGER,
    PRIMARY KEY (turn_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_tool_turn ON tool_calls(turn_id);
CREATE INDEX IF NOT EXISTS ix_tool_name ON tool_calls(tool, started_at DESC);

CREATE TABLE IF NOT EXISTS trace_sync (
    session_id TEXT PRIMARY KEY,
    last_assistant_idx INTEGER NOT NULL DEFAULT -1,
    updated_at REAL NOT NULL
);
"""


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _clip(value: Any, n: int) -> str:
    s = str(value or "")
    return s if len(s) <= n else s[:n]


def _ts_iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), _TZ).isoformat(timespec="seconds")
    except Exception:
        return ""


def _status_of(events: list[dict[str, Any]], result: dict[str, Any] | None) -> str:
    rd = (result or {}).get("detail") or {}
    if rd.get("error"):
        return "error"
    if any(e.get("type") == "interrupted" for e in events) or rd.get("cancelled"):
        return "cancelled"
    if result is None:
        return "incomplete"
    return "ok"


def _tool_spans(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pending: dict[str, list[dict[str, Any]]] = {}
    spans: list[dict[str, Any]] = []
    for evt in events:
        etype = evt.get("type")
        detail = evt.get("detail") or {}
        if etype == "tool_use":
            tool = str(detail.get("tool") or "?")
            args = detail.get("args") if isinstance(detail.get("args"), dict) else {}
            pending.setdefault(tool, []).append({
                "ts": float(evt.get("ts") or 0), "args": args,
            })
            continue
        if etype != "tool_result":
            continue
        tool = str(detail.get("tool") or "?")
        end = float(evt.get("ts") or 0)
        duration_ms = _int(detail.get("duration_ms"))
        use = pending[tool].pop(0) if pending.get(tool) else {}
        start = float(use.get("ts") or 0) or (end - duration_ms / 1000.0)
        args = use.get("args") or {}
        spans.append({
            "tool": tool,
            "command": str(args.get("command") or "") if tool in ("Bash", "PowerShell") else "",
            "description": str(args.get("description") or "") if tool in ("Bash", "PowerShell") else "",
            "started_at": start,
            "ended_at": end,
            "duration_ms": duration_ms,
            "exec_ms": detail.get("exec_ms"),
            "queue_ms": detail.get("queue_ms"),
            "batch_size": _int(detail.get("batch_size")) or 1,
            "ok": detail.get("ok"),
            "timed_out": 1 if detail.get("timed_out") else 0,
            "exit_code": detail.get("exit_code"),
        })
    return spans


def _tool_wall_ms(spans: list[dict[str, Any]]) -> int:
    intervals = sorted(
        (float(s.get("started_at") or 0), float(s.get("ended_at") or 0))
        for s in spans if s.get("ended_at")
    )
    if not intervals:
        return 0
    total = 0.0
    cur_start, cur_end = intervals[0]
    for start, end in intervals[1:]:
        if start > cur_end:
            total += max(0.0, cur_end - cur_start)
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    total += max(0.0, cur_end - cur_start)
    return int(round(total * 1000))


def _infer_skill(session: Any, events: list[dict[str, Any]]) -> str:
    allowed = getattr(session, "allowed_skills", None) or []
    if isinstance(allowed, list) and allowed:
        return str(allowed[0])
    for evt in events:
        d = evt.get("detail") or {}
        if evt.get("type") == "skill_stage" and d.get("skill"):
            return str(d.get("skill"))
        if evt.get("type") == "tool_use" and d.get("args", {}).get("skill"):
            return str(d.get("args", {}).get("skill"))
    return ""


def _find_user_message(session: Any, msg: Any) -> Any:
    last_user = None
    target_idx = getattr(msg, "idx", None)
    for m in session.messages:
        if target_idx is not None and getattr(m, "idx", None) == target_idx:
            break
        if m.role == "user":
            last_user = m
    return last_user


def build_turn(session: Any, msg: Any) -> dict[str, Any] | None:
    """从一条 assistant.events 构造 trace 行；没有 events 返回 None。"""
    events = list(getattr(msg, "events", None) or [])
    if not events:
        return None
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    init = next((e for e in events if e.get("type") == "init"), None)
    rd = (result or {}).get("detail") or {}
    idet = (init or {}).get("detail") or {}
    llm_events = [e for e in events if e.get("type") == "llm_call"]
    spans = _tool_spans(events)
    wait_user_ms = sum(
        _int((e.get("detail") or {}).get("duration_ms"))
        for e in events
        if e.get("type") == "tool_result" and (
            (e.get("detail") or {}).get("wait_user")
            or "ask_user_question" in str((e.get("detail") or {}).get("tool") or "")
        )
    )
    start_ts = float(events[0].get("ts") or getattr(msg, "created_at", time.time()))
    end_ts = float(events[-1].get("ts") or start_ts)
    elapsed_ms = _int(rd.get("elapsed_ms")) or int(max(0.0, end_ts - start_ts) * 1000)
    tool_count = _int(rd.get("tool_count")) or sum(
        1 for e in events if e.get("type") == "tool_use")
    tool_wall = _int(rd.get("tool_wall_ms")) or _tool_wall_ms(spans)
    tool_ms = _int(rd.get("tool_ms")) or sum(_int(s.get("duration_ms")) for s in spans)
    slowest = max(spans, key=lambda s: _int(s.get("duration_ms")), default={})
    if llm_events:
        llm_calls = len(llm_events)
        input_tokens = sum(_int((e.get("detail") or {}).get("input_tokens")) for e in llm_events)
        output_tokens = sum(_int((e.get("detail") or {}).get("output_tokens")) for e in llm_events)
        cache_read = sum(_int((e.get("detail") or {}).get("cache_read_tokens")) for e in llm_events)
        llm_call_ms = sum(_int((e.get("detail") or {}).get("duration_ms")) for e in llm_events)
        llm_ttft_ms = sum(_int((e.get("detail") or {}).get("ttft_ms")) for e in llm_events)
    else:
        llm_calls = _int(rd.get("llm_calls"))
        input_tokens = _int(rd.get("input_tokens"))
        output_tokens = _int(rd.get("output_tokens"))
        cache_read = _int(rd.get("cache_read_tokens"))
        llm_call_ms = 0
        llm_ttft_ms = 0
    media_in = media_out = 0
    for evt in events:
        if evt.get("type") != "tool_result":
            continue
        u = (evt.get("detail") or {}).get("usage")
        if isinstance(u, dict):
            media_in += _int(u.get("input_tokens") or u.get("prompt_tokens"))
            media_out += _int(u.get("output_tokens") or u.get("completion_tokens"))
    last_user = _find_user_message(session, msg)
    user_text = getattr(last_user, "text", "") if last_user else ""
    title = str(getattr(session, "title", "") or "")
    if not title:
        first_user = next((m for m in session.messages if m.role == "user"), None)
        title = (getattr(first_user, "text", "") if first_user else "")[:80]
    models = [str((e.get("detail") or {}).get("model") or "") for e in llm_events]
    model = (rd.get("model") or idet.get("model") or getattr(msg, "model", "")
             or next((m for m in models if m), ""))
    turn_index = 1 + sum(
        1 for m in session.messages
        if getattr(m, "idx", 1 << 30) < getattr(msg, "idx", 0)
        and m.role == "assistant" and getattr(m, "events", None)
    )
    return {
        "turn_id": f"{getattr(session, 'id', '')}:{getattr(msg, 'idx', 0)}",
        "session_id": str(getattr(session, "id", "")),
        "user_id": str(getattr(session, "user_id", "") or "default"),
        "turn_index": turn_index,
        "user_message_idx": getattr(last_user, "idx", None),
        "assistant_message_idx": getattr(msg, "idx", None),
        "started_at": start_ts,
        "ended_at": end_ts,
        "elapsed_ms": elapsed_ms,
        "status": _status_of(events, result),
        "model": str(model or ""),
        "route": str(idet.get("route") or ""),
        "skill": _infer_skill(session, events),
        "title": _clip(title, 200),
        "user_text": _clip(user_text, 2000),
        "tool_count": tool_count,
        "llm_calls": llm_calls,
        "tool_wall_ms": tool_wall,
        "tool_ms": tool_ms,
        "wait_user_ms": wait_user_ms,
        "llm_call_ms": llm_call_ms,
        "llm_ttft_ms": llm_ttft_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "media_input_tokens": media_in,
        "media_output_tokens": media_out,
        "cost_usd": float(rd.get("total_cost_usd") or 0.0),
        "error": _clip(rd.get("error") or "", 500),
        "updated_at": time.time(),
        "llm_events": llm_events,
        "spans": spans,
        "slowest_tool": slowest.get("tool", ""),
        "slowest_ms": _int(slowest.get("duration_ms")),
    }


class TraceIndex:
    def __init__(self, path: Path | str | None = None) -> None:
        p = env("ADCREATIVEBUDDY_TRACE_DB")
        self.path = Path(path or p) if (path or p) else data_path(
            "state/trace.db", REPO_ROOT / "var" / "trace.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._local = threading.local()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=15)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=10000")
            self._local.conn = conn
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._conn()
            conn.executescript(_SCHEMA)
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(turns)")}
            if "wait_user_ms" not in existing:
                conn.execute("ALTER TABLE turns ADD COLUMN wait_user_ms INTEGER NOT NULL DEFAULT 0")
            conn.commit()

    def record_message(self, session: Any, msg: Any) -> bool:
        row = build_turn(session, msg)
        if row is None:
            return False
        llm_events = row.pop("llm_events", [])
        spans = row.pop("spans", [])
        row.pop("slowest_tool", None)
        row.pop("slowest_ms", None)
        with self._lock:
            conn = self._conn()
            try:
                conn.execute(
                    """INSERT INTO turns (
                       turn_id, session_id, user_id, turn_index, user_message_idx,
                       assistant_message_idx, started_at, ended_at, elapsed_ms, status,
                       model, route, skill, title, user_text, tool_count, llm_calls,
                       tool_wall_ms, tool_ms, wait_user_ms, llm_call_ms, llm_ttft_ms,
                       input_tokens, output_tokens, cache_read_tokens,
                       media_input_tokens, media_output_tokens, cost_usd, error, updated_at
                    ) VALUES (:turn_id,:session_id,:user_id,:turn_index,:user_message_idx,
                       :assistant_message_idx,:started_at,:ended_at,:elapsed_ms,:status,
                       :model,:route,:skill,:title,:user_text,:tool_count,:llm_calls,
                       :tool_wall_ms,:tool_ms,:wait_user_ms,:llm_call_ms,:llm_ttft_ms,
                       :input_tokens,:output_tokens,:cache_read_tokens,
                       :media_input_tokens,:media_output_tokens,:cost_usd,:error,:updated_at)
                    ON CONFLICT(turn_id) DO UPDATE SET
                       session_id=excluded.session_id, user_id=excluded.user_id,
                       turn_index=excluded.turn_index,
                       user_message_idx=excluded.user_message_idx,
                       assistant_message_idx=excluded.assistant_message_idx,
                       started_at=excluded.started_at, ended_at=excluded.ended_at,
                       elapsed_ms=excluded.elapsed_ms, status=excluded.status,
                       model=excluded.model, route=excluded.route, skill=excluded.skill,
                       title=excluded.title, user_text=excluded.user_text,
                       tool_count=excluded.tool_count, llm_calls=excluded.llm_calls,
                       tool_wall_ms=excluded.tool_wall_ms, tool_ms=excluded.tool_ms,
                       wait_user_ms=excluded.wait_user_ms,
                       llm_call_ms=excluded.llm_call_ms, llm_ttft_ms=excluded.llm_ttft_ms,
                       input_tokens=excluded.input_tokens, output_tokens=excluded.output_tokens,
                       cache_read_tokens=excluded.cache_read_tokens,
                       media_input_tokens=excluded.media_input_tokens,
                       media_output_tokens=excluded.media_output_tokens,
                       cost_usd=excluded.cost_usd, error=excluded.error,
                       updated_at=excluded.updated_at""",
                    row,
                )
                conn.execute("DELETE FROM llm_calls WHERE turn_id=?", (row["turn_id"],))
                for i, evt in enumerate(llm_events):
                    d = evt.get("detail") or {}
                    conn.execute(
                        """INSERT INTO llm_calls (
                           turn_id, session_id, seq, model, started_at, ttft_ms,
                           duration_ms, generation_ms, input_tokens, output_tokens,
                           reasoning_tokens, cache_read_tokens, tok_per_s, rate_unit,
                           status, finish_reason, http_status)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (row["turn_id"], row["session_id"],
                         _int(d.get("seq")) or i + 1, str(d.get("model") or ""),
                         float(d.get("started_at") or evt.get("ts") or 0),
                         _int(d.get("ttft_ms")), _int(d.get("duration_ms")),
                         _int(d.get("generation_ms")), _int(d.get("input_tokens")),
                         _int(d.get("output_tokens")), _int(d.get("reasoning_tokens")),
                         _int(d.get("cache_read_tokens")), float(d.get("tok_per_s") or 0),
                         str(d.get("rate_unit") or "tok/s"), str(d.get("status") or "ok"),
                         str(d.get("finish_reason") or ""), _int(d.get("http_status"))),
                    )
                conn.execute("DELETE FROM tool_calls WHERE turn_id=?", (row["turn_id"],))
                for i, span in enumerate(spans):
                    conn.execute(
                        """INSERT INTO tool_calls (
                           turn_id, session_id, seq, tool, command, description,
                           started_at, ended_at, duration_ms, exec_ms, queue_ms,
                           batch_size, ok, timed_out, exit_code)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (row["turn_id"], row["session_id"], i + 1, span.get("tool") or "",
                         _clip(span.get("command") or "", 2000),
                         _clip(span.get("description") or "", 500),
                         float(span.get("started_at") or 0), float(span.get("ended_at") or 0),
                         _int(span.get("duration_ms")), span.get("exec_ms"),
                         span.get("queue_ms"), _int(span.get("batch_size")) or 1,
                         None if span.get("ok") is None else (1 if span.get("ok") else 0),
                         _int(span.get("timed_out")), span.get("exit_code")),
                    )
                conn.execute(
                    """INSERT INTO trace_sync(session_id, last_assistant_idx, updated_at)
                       VALUES (?,?,?)
                       ON CONFLICT(session_id) DO UPDATE SET
                         last_assistant_idx=excluded.last_assistant_idx,
                         updated_at=excluded.updated_at""",
                    (row["session_id"], _int(getattr(msg, "idx", -1)), time.time()),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                logger.exception("trace.record_fail · sid=%s idx=%s",
                                 getattr(session, "id", ""), getattr(msg, "idx", -1))
                return False

    def record_session(self, session: Any) -> int:
        count = 0
        for msg in getattr(session, "messages", []) or []:
            if msg.role == "assistant" and getattr(msg, "events", None):
                count += 1 if self.record_message(session, msg) else 0
        return count

    def backfill_sessions(self, sessions: Iterable[Any], force: bool = False) -> dict[str, int]:
        indexed = skipped = 0
        for session in sessions:
            msgs = [m for m in getattr(session, "messages", []) or []
                    if m.role == "assistant" and getattr(m, "events", None)]
            last_idx = max((getattr(m, "idx", -1) for m in msgs), default=-1)
            try:
                row = self._conn().execute(
                    "SELECT last_assistant_idx FROM trace_sync WHERE session_id=?",
                    (str(getattr(session, "id", "")),)).fetchone()
            except Exception:
                row = None
            prev = int(row["last_assistant_idx"]) if row else -1
            if not force and prev == last_idx:
                skipped += 1
                continue
            indexed += self.record_session(session)
        return {"indexed": indexed, "skipped": skipped}

    # ── 查询过滤 ──────────────────────────────────────────────
    @staticmethod
    def _where(filters: dict[str, Any]) -> tuple[str, list[Any]]:
        clauses = ["1=1"]
        args: list[Any] = []
        user = (filters.get("user") or "").strip()
        skill = (filters.get("skill") or "").strip()
        model = (filters.get("model") or "").strip()
        status = (filters.get("status") or "").strip()
        q = (filters.get("q") or "").strip()
        if user:
            clauses.append("t.user_id=?")
            args.append(user)
        if skill:
            clauses.append("t.skill=?")
            args.append(skill)
        if status:
            clauses.append("t.status=?")
            args.append(status)
        if model:
            clauses.append("(t.model=? OR EXISTS (SELECT 1 FROM llm_calls l WHERE l.turn_id=t.turn_id AND l.model=?))")
            args.extend([model, model])
        if q:
            like = f"%{q}%"
            clauses.append("(t.session_id LIKE ? OR t.title LIKE ? OR t.user_text LIKE ?)")
            args.extend([like, like, like])
        if filters.get("from_ts"):
            clauses.append("t.started_at>=?")
            args.append(float(filters["from_ts"]))
        if filters.get("to_ts"):
            clauses.append("t.started_at<=?")
            args.append(float(filters["to_ts"]))
        return " AND ".join(clauses), args

    def filters(self) -> dict[str, list[str]]:
        def col(sql: str) -> list[str]:
            try:
                return [str(r[0]) for r in self._conn().execute(sql).fetchall() if r[0]]
            except Exception:
                return []
        models = sorted(set(
            col("SELECT DISTINCT model FROM turns WHERE model<>''")
            + col("SELECT DISTINCT model FROM llm_calls WHERE model<>''")
        ))
        return {
            "users": col("SELECT DISTINCT user_id FROM turns WHERE user_id<>'' ORDER BY user_id"),
            "skills": col("SELECT DISTINCT skill FROM turns WHERE skill<>'' ORDER BY skill"),
            "models": models,
            "statuses": col("SELECT DISTINCT status FROM turns WHERE status<>'' ORDER BY status"),
        }

    def list_sessions(self, filters: dict[str, Any], limit: int = 50,
                      offset: int = 0, sort: str = "last") -> dict[str, Any]:
        where, args = self._where(filters)
        order = {
            "last": "last_activity DESC",
            "duration": "elapsed_ms DESC",
            "turns": "turn_count DESC",
            "tokens": "tokens DESC",
            "cost": "cost_usd DESC",
        }.get(sort, "last_activity DESC")
        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        conn = self._conn()
        total = conn.execute(
            f"SELECT COUNT(DISTINCT t.session_id) FROM turns t WHERE {where}", args
        ).fetchone()[0]
        rows = conn.execute(
            f"""SELECT t.session_id,
                       MAX(t.user_id) AS user_id,
                       MAX(t.title) AS title,
                       COUNT(*) AS turn_count,
                       SUM(t.elapsed_ms) AS elapsed_ms,
                       SUM(t.tool_wall_ms) AS tool_wall_ms,
                       SUM(t.llm_call_ms) AS llm_call_ms,
                       SUM(t.input_tokens + t.output_tokens + t.media_input_tokens + t.media_output_tokens) AS tokens,
                       SUM(t.cost_usd) AS cost_usd,
                       MAX(t.ended_at) AS last_activity,
                       MIN(t.started_at) AS first_activity,
                       SUM(CASE WHEN t.status='error' THEN 1 ELSE 0 END) AS error_turns,
                       SUM(CASE WHEN t.status='cancelled' THEN 1 ELSE 0 END) AS cancelled_turns,
                       GROUP_CONCAT(DISTINCT t.model) AS models,
                       GROUP_CONCAT(DISTINCT t.skill) AS skills
                FROM turns t WHERE {where}
                GROUP BY t.session_id
                ORDER BY {order}
                LIMIT ? OFFSET ?""", [*args, limit, offset]
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["trace"] = {
                "turn_count": d.pop("turn_count"),
                "elapsed_ms": d.pop("elapsed_ms"),
                "tool_wall_ms": d.pop("tool_wall_ms"),
                "llm_call_ms": d.pop("llm_call_ms"),
                "error_turns": d.pop("error_turns"),
                "cancelled_turns": d.pop("cancelled_turns"),
            }
            d["usage"] = {"total_tokens": d.pop("tokens"), "total_cost_cny": d.pop("cost_usd")}
            out.append(d)
        return {"sessions": out, "total": total, "limit": limit, "offset": offset,
                "filters": self.filters()}

    @staticmethod
    def _percentile(values: list[float], p: float) -> int:
        if not values:
            return 0
        vals = sorted(values)
        idx = min(len(vals) - 1, max(0, int(round((len(vals) - 1) * p))))
        return int(round(vals[idx]))

    def stats(self, filters: dict[str, Any]) -> dict[str, Any]:
        where, args = self._where(filters)
        rows = self._conn().execute(
            f"""SELECT t.* FROM turns t WHERE {where} ORDER BY t.started_at ASC""", args
        ).fetchall()
        turns = [dict(r) for r in rows]
        durations = [float(t["elapsed_ms"] or 0) for t in turns]
        session_ids = {t["session_id"] for t in turns}
        total_elapsed = sum(durations)
        wait_total = sum(int(t["wait_user_ms"] or 0) for t in turns)
        tool_wall_total = sum(int(t["tool_wall_ms"] or 0) for t in turns)
        llm_total = sum(int(t["llm_call_ms"] or 0) for t in turns)
        summary = {
            "sessions": len(session_ids),
            "turns": len(turns),
            "elapsed_ms": int(total_elapsed),
            "avg_ms": int(round(total_elapsed / len(turns))) if turns else 0,
            "p50_ms": self._percentile(durations, .50),
            "p90_ms": self._percentile(durations, .90),
            "p99_ms": self._percentile(durations, .99),
            "tool_wall_ms": tool_wall_total,
            "tool_busy_ms": max(0, tool_wall_total - wait_total),
            "wait_user_ms": wait_total,
            "llm_call_ms": llm_total,
            "other_ms": max(0, int(total_elapsed) - tool_wall_total - llm_total),
            "input_tokens": sum(int(t["input_tokens"] or 0) for t in turns),
            "output_tokens": sum(int(t["output_tokens"] or 0) for t in turns),
            "media_input_tokens": sum(int(t["media_input_tokens"] or 0) for t in turns),
            "media_output_tokens": sum(int(t["media_output_tokens"] or 0) for t in turns),
            "errors": sum(1 for t in turns if t["status"] == "error"),
            "cancelled": sum(1 for t in turns if t["status"] == "cancelled"),
            "cost_usd": sum(float(t["cost_usd"] or 0) for t in turns),
        }
        # 日趋势（UTC+8）
        buckets: dict[str, list[dict[str, Any]]] = {}
        for t in turns:
            try:
                day = datetime.fromtimestamp(float(t["started_at"]), _TZ).strftime("%Y-%m-%d")
            except Exception:
                continue
            buckets.setdefault(day, []).append(t)
        trend = []
        for day in sorted(buckets):
            vals = [float(x["elapsed_ms"] or 0) for x in buckets[day]]
            llm_ms = sum(int(x["llm_call_ms"] or 0) for x in buckets[day])
            tool_wall = sum(int(x["tool_wall_ms"] or 0) for x in buckets[day])
            wait_ms = sum(int(x["wait_user_ms"] or 0) for x in buckets[day])
            elapsed = sum(int(x["elapsed_ms"] or 0) for x in buckets[day])
            trend.append({
                "date": day,
                "turns": len(vals),
                "avg_ms": int(round(sum(vals) / len(vals))) if vals else 0,
                "p90_ms": self._percentile(vals, .90),
                "tokens": sum(int(x["input_tokens"] + x["output_tokens"]) for x in buckets[day]),
                "elapsed_ms": elapsed,
                "llm_ms": llm_ms,
                "tool_busy_ms": max(0, tool_wall - wait_ms),
                "wait_ms": wait_ms,
                "other_ms": max(0, elapsed - tool_wall - llm_ms),
            })
        # 轮次延迟分布
        buckets_ms = [0, 10_000, 30_000, 60_000, 180_000, 600_000, 1_800_000, 10**15]
        labels = ["<10s", "10–30s", "30–60s", "1–3m", "3–10m", "10–30m", ">30m"]
        histogram = [{"label": labels[i], "count": 0} for i in range(len(labels))]
        for d in durations:
            for i in range(len(labels)):
                if buckets_ms[i] <= d < buckets_ms[i + 1]:
                    histogram[i]["count"] += 1
                    break
        # Top 慢会话
        sess_agg: dict[str, dict[str, Any]] = {}
        for t in turns:
            sid = str(t["session_id"])
            row = sess_agg.setdefault(sid, {
                "session_id": sid, "user_id": t["user_id"], "title": t["title"],
                "turns": 0, "elapsed_ms": 0, "tokens": 0, "errors": 0,
                "models": set(), "skills": set(), "last_activity": 0,
            })
            row["turns"] += 1
            row["elapsed_ms"] += int(t["elapsed_ms"] or 0)
            row["tokens"] += int(t["input_tokens"] or 0) + int(t["output_tokens"] or 0)
            if t["status"] == "error":
                row["errors"] += 1
            if t["model"]:
                row["models"].add(t["model"])
            if t["skill"]:
                row["skills"].add(t["skill"])
            row["last_activity"] = max(row["last_activity"], float(t["ended_at"] or 0))
        top_sessions = []
        for row in sorted(sess_agg.values(), key=lambda x: -x["elapsed_ms"])[:12]:
            row["models"] = ", ".join(sorted(row["models"]))
            row["skills"] = ", ".join(sorted(row["skills"]))
            top_sessions.append(row)
        # Top 慢轮次
        top = sorted(turns, key=lambda x: float(x["elapsed_ms"] or 0), reverse=True)[:12]
        top_turns = [{
            "turn_id": x["turn_id"], "session_id": x["session_id"],
            "turn_index": x["turn_index"], "user_id": x["user_id"],
            "title": x["title"], "skill": x["skill"], "model": x["model"],
            "started_at": x["started_at"], "elapsed_ms": x["elapsed_ms"],
            "status": x["status"], "tokens": int(x["input_tokens"] + x["output_tokens"]),
            "llm_calls": x["llm_calls"], "tool_count": x["tool_count"],
        } for x in top]
        # 工具聚合（P50/P90）
        tool_rows = self._conn().execute(
            f"""SELECT c.tool, c.duration_ms, c.ok, c.timed_out
                FROM tool_calls c JOIN turns t ON t.turn_id=c.turn_id
                WHERE {where}""", args
        ).fetchall()
        tool_agg: dict[str, list[dict[str, Any]]] = {}
        for r in tool_rows:
            tool_agg.setdefault(str(r["tool"]), []).append(dict(r))
        tools = []
        for tool, items in tool_agg.items():
            vals = [float(x["duration_ms"] or 0) for x in items]
            tools.append({
                "tool": tool, "count": len(vals), "total_ms": int(sum(vals)),
                "avg_ms": int(round(sum(vals) / len(vals))) if vals else 0,
                "min_ms": int(min(vals)) if vals else 0,
                "p25_ms": self._percentile(vals, .25),
                "p50_ms": self._percentile(vals, .50),
                "p75_ms": self._percentile(vals, .75),
                "p90_ms": self._percentile(vals, .90),
                "p99_ms": self._percentile(vals, .99),
                "max_ms": int(max(vals)) if vals else 0,
                "fail_count": sum(1 for x in items if x["ok"] == 0),
                "timeout_count": sum(1 for x in items if x["timed_out"]),
            })
        tools.sort(key=lambda x: (-x["total_ms"], -x["count"], x["tool"]))
        # 模型聚合
        model_rows = self._conn().execute(
            f"""SELECT l.model, l.duration_ms, l.ttft_ms, l.output_tokens, l.generation_ms,
                       l.status
                FROM llm_calls l JOIN turns t ON t.turn_id=l.turn_id
                WHERE {where}""", args
        ).fetchall()
        model_agg: dict[str, list[dict[str, Any]]] = {}
        for r in model_rows:
            model_agg.setdefault(str(r["model"]), []).append(dict(r))
        models = []
        for model, items in model_agg.items():
            durs = [float(x["duration_ms"] or 0) for x in items]
            ttfts = [float(x["ttft_ms"] or 0) for x in items]
            gen_ms = sum(float(x["generation_ms"] or 0) for x in items)
            out_tok = sum(int(x["output_tokens"] or 0) for x in items)
            models.append({
                "model": model, "count": len(items),
                "total_ms": int(sum(durs)),
                "avg_ms": int(round(sum(durs) / len(items))) if items else 0,
                "avg_ttft_ms": int(round(sum(ttfts) / len(items))) if items else 0,
                "output_tokens": out_tok,
                "avg_tok_per_s": round(out_tok / (gen_ms / 1000.0), 2) if gen_ms > 0 and out_tok else 0.0,
                "errors": sum(1 for x in items if x["status"] == "error"),
            })
        models.sort(key=lambda x: (-x["count"], x["model"]))
        skill_agg: dict[str, int] = {}
        for t in turns:
            skill = str(t["skill"] or "(未标记)")
            skill_agg[skill] = skill_agg.get(skill, 0) + 1
        return {
            "summary": summary,
            "trend": trend,
            "duration_histogram": histogram,
            "top_sessions": top_sessions,
            "top_turns": top_turns,
            "tools": tools,
            "models": models,
            "skills": [{"skill": k, "turns": v} for k, v in
                       sorted(skill_agg.items(), key=lambda kv: -kv[1])],
            "filters": self.filters(),
        }

    def export(self, filters: dict[str, Any], fmt: str = "json") -> tuple[str, str, str]:
        where, args = self._where(filters)
        rows = self._conn().execute(
            f"""SELECT * FROM turns t WHERE {where}
                ORDER BY t.started_at DESC LIMIT 5000""", args
        ).fetchall()
        turns = [dict(r) for r in rows]
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([
                "turn_id", "session_id", "turn_index", "user_id", "title", "skill",
                "model", "started_at", "elapsed_ms", "status", "llm_calls",
                "tool_count", "tool_wall_ms", "llm_call_ms", "input_tokens",
                "output_tokens", "media_input_tokens", "media_output_tokens",
                "cost_usd", "error",
            ])
            for t in turns:
                writer.writerow([
                    t["turn_id"], t["session_id"], t["turn_index"], t["user_id"],
                    t["title"], t["skill"], t["model"], _ts_iso(t["started_at"]),
                    t["elapsed_ms"], t["status"], t["llm_calls"], t["tool_count"],
                    t["tool_wall_ms"], t["llm_call_ms"], t["input_tokens"],
                    t["output_tokens"], t["media_input_tokens"],
                    t["media_output_tokens"], t["cost_usd"], t["error"],
                ])
            return "text/csv; charset=utf-8", "trace_export.csv", buf.getvalue()
        payload = {
            "generated_at": _ts_iso(time.time()),
            "filters": filters,
            "turns": turns,
            "stats": self.stats(filters).get("summary"),
        }
        return ("application/json; charset=utf-8", "trace_export.json",
                json.dumps(payload, ensure_ascii=False, indent=2))


_INDEX: TraceIndex | None = None
_INDEX_LOCK = threading.Lock()


def get_trace_index() -> TraceIndex:
    global _INDEX
    if _INDEX is None:
        with _INDEX_LOCK:
            if _INDEX is None:
                _INDEX = TraceIndex()
    return _INDEX
