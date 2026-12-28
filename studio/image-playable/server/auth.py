"""AdCreativeBuddy local authentication backed by SQLite (`users.db`).

Authentication modes:
  - Default single-user mode (`AUTH_DISABLED=1`): skips login and runs as a local admin user.
  - Multi-user local auth (`AUTH_DISABLED=0`): username/password login with HttpOnly session
    cookie (`adcreativebuddy_session`, TTL 24h) and optional `X-API-Key` (`acb_*`).
- Database location: `$ADCREATIVEBUDDY_DATA_ROOT/state/users.db` (overridable via `AUTH_USERS_DB`).
- Password hash: `pbkdf2_hmac(sha256, 200_000 iters)`.
- Activity / events: `t_user_activity_daily` + `t_user_events`.

routers:
    /api/auth/login | /logout | /me | /change_password
    /api/events/track
    /api/admin/users (+approve/reject/disable/enable/set_admin/DELETE)
    /api/admin/stats/activity · /api/admin/events · /api/admin/api_keys
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

logger = logging.getLogger("adcreativebuddy.auth")


# ------------------------------------------------------------------
# Constants
# ------------------------------------------------------------------

SESSION_COOKIE_NAME = "adcreativebuddy_session"
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", 24 * 3600))
# 滑动续期阈值: 剩余时长 < SLIDE_RENEW_WHEN_LEFT_SECONDS 时才写库刷新
SLIDE_RENEW_WHEN_LEFT_SECONDS = SESSION_TTL_SECONDS // 2
# session.last_seen_at 的写节流:同一 session 在此秒数内的重复请求不再写库
SESSION_TOUCH_MIN_INTERVAL = 60

PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
PBKDF2_ALGO = "sha256"

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,32}$")

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_DISABLED = "disabled"

_VALID_STATUSES = {STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED, STATUS_DISABLED}

SCHEMA = """
CREATE TABLE IF NOT EXISTS t_users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    status        TEXT NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    approved_at   TEXT,
    approved_by   INTEGER,
    note          TEXT
);
CREATE INDEX IF NOT EXISTS ix_users_status ON t_users(status);

CREATE TABLE IF NOT EXISTS t_sessions (
    session_id   TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ip           TEXT,
    ua           TEXT,
    FOREIGN KEY (user_id) REFERENCES t_users(id)
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON t_sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_sessions_expires ON t_sessions(expires_at);

-- 用户活跃日粒度聚合(按本地日期分桶,见 LOCAL_TZ_OFFSET_HOURS)
CREATE TABLE IF NOT EXISTS t_user_activity_daily (
    date_local  TEXT NOT NULL,           -- YYYY-MM-DD (本地时区,默认 UTC+8)
    user_id     INTEGER NOT NULL,
    hit_count   INTEGER NOT NULL DEFAULT 0,
    first_seen  TEXT NOT NULL,           -- UTC ISO8601
    last_seen   TEXT NOT NULL,           -- UTC ISO8601
    PRIMARY KEY (date_local, user_id)
);
CREATE INDEX IF NOT EXISTS ix_activity_date ON t_user_activity_daily(date_local);
CREATE INDEX IF NOT EXISTS ix_activity_user ON t_user_activity_daily(user_id);

-- 用户行为事件明细(单击爆款簇 / 触发生图 等)
CREATE TABLE IF NOT EXISTS t_user_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL,
    event_type        TEXT NOT NULL,     -- 'page_view'|'session_create'|'chat_send'|'image_gen'|'skill_run'|'deliver'|'share_view'
    cluster_id        TEXT,
    example_key       TEXT,
    knowledge_version TEXT,
    extra             TEXT,              -- 预留:JSON blob
    created_at        TEXT NOT NULL,     -- UTC ISO8601
    ip                TEXT,
    ua                TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_user       ON t_user_events(user_id);
CREATE INDEX IF NOT EXISTS ix_events_type       ON t_user_events(event_type);
CREATE INDEX IF NOT EXISTS ix_events_created    ON t_user_events(created_at);
CREATE INDEX IF NOT EXISTS ix_events_cluster    ON t_user_events(cluster_id);

-- API Key:给外部服务/脚本的非交互鉴权。由 admin 签发，绑定一个已存在的 user_id。
-- key_prefix 前 8 字符明文，用于索引过滤；key_hash 存 sha256(full_key) 的 hex。
-- 高熵随机 key（32 字节 token_urlsafe）无需 pbkdf2，sha256 查表即可。
CREATE TABLE IF NOT EXISTS t_api_keys (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key_prefix    TEXT NOT NULL,
    key_hash      TEXT NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL,
    name          TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    created_by    INTEGER NOT NULL,
    expires_at    TEXT,
    revoked_at    TEXT,
    last_used_at  TEXT,
    use_count     INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id)    REFERENCES t_users(id),
    FOREIGN KEY (created_by) REFERENCES t_users(id)
);
CREATE INDEX IF NOT EXISTS ix_api_keys_prefix ON t_api_keys(key_prefix, revoked_at);
CREATE INDEX IF NOT EXISTS ix_api_keys_user   ON t_api_keys(user_id);
"""

# 日期分桶用的本地时区(小时偏移量);团队在中国,默认 UTC+8
LOCAL_TZ_OFFSET_HOURS = int(os.environ.get("AUTH_LOCAL_TZ_OFFSET_HOURS", "8"))
# 单用户 activity 写库节流(秒);同一分钟内的连续请求不重复写
ACTIVITY_WRITE_THROTTLE_SECONDS = 60


# ------------------------------------------------------------------
# 时间 / DB 工具
# ------------------------------------------------------------------

def _now_utc() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _parse_iso(s: str) -> datetime:
    if not s:
        return _now_utc() - timedelta(days=365)
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except Exception:
        return _now_utc() - timedelta(days=365)


def _local_date_from_utc(dt_utc: datetime) -> date:
    """把 UTC datetime 换算到本地日期(默认 UTC+8)。用于 activity 分桶。"""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)
    local = dt_utc + timedelta(hours=LOCAL_TZ_OFFSET_HOURS)
    return local.date()


def _local_today_str() -> str:
    return _local_date_from_utc(_now_utc()).isoformat()


def _local_date_str(offset_days: int = 0) -> str:
    d = _local_date_from_utc(_now_utc()) + timedelta(days=offset_days)
    return d.isoformat()


def _local_date_start_utc_iso(local_date_str: str) -> str:
    """给定本地日期字符串,返回它当天 00:00 本地时对应的 UTC ISO。
    用来在 t_user_events.created_at(UTC)上做"属于本地某日起"的截断比较。"""
    d = date.fromisoformat(local_date_str)
    local_midnight_as_utc = datetime(d.year, d.month, d.day, tzinfo=UTC)
    return _iso(local_midnight_as_utc - timedelta(hours=LOCAL_TZ_OFFSET_HOURS))


class UsersDB:
    """SQLite users.db 连接包装。
    - 每个线程持有一个自己的 sqlite3 connection(threading.local),避免每次查询都
      open/close 的开销;FastAPI 把 sync handler 分派到 threadpool,每个 worker
      线程复用同一个 conn。
    - WAL 模式 + busy_timeout=30s 让 SQLite 自己在文件层面处理读写并发;无需
      Python 侧全局锁。
    - schema 迁移在构造时(主线程)一次性完成;之后其他线程直接读到最终 schema。
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._tls = threading.local()
        self._init_schema()

    def _new_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA synchronous = NORMAL;")   # WAL 下更安全的默认
        return conn

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._tls, "conn", None)
        if c is None:
            c = self._new_conn()
            self._tls.conn = c
        return c

    def _init_schema(self) -> None:
        conn = self._conn()
        conn.executescript(SCHEMA)
        # 迁移:老库的 t_users 里没有 last_active_at 列
        cols = [r[1] for r in conn.execute("PRAGMA table_info(t_users)")]
        if "last_active_at" not in cols:
            conn.execute("ALTER TABLE t_users ADD COLUMN last_active_at TEXT")
        # 迁移:老库的 t_api_keys 里没有 use_count 列
        ak_cols = [r[1] for r in conn.execute("PRAGMA table_info(t_api_keys)")]
        if ak_cols and "use_count" not in ak_cols:
            conn.execute(
                "ALTER TABLE t_api_keys ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0"
            )
        conn.commit()

    def execute(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        conn = self._conn()
        cur = conn.execute(sql, params)
        rows = list(cur.fetchall())
        conn.commit()
        return rows

    def execute_returning_lastid(self, sql: str, params: tuple = ()) -> int:
        conn = self._conn()
        cur = conn.execute(sql, params)
        conn.commit()
        return int(cur.lastrowid or 0)

    def executemany(self, sql: str, seq: Iterable[tuple]) -> None:
        conn = self._conn()
        conn.executemany(sql, list(seq))
        conn.commit()


# ------------------------------------------------------------------
# 密码 hash
# ------------------------------------------------------------------

def hash_password(password: str) -> str:
    """返回 "pbkdf2_sha256$iters$salt_hex$hash_hex"。"""
    if not password or len(password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    if len(password) > 128:
        raise HTTPException(400, "密码不能超过 128 位")
    salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac(PBKDF2_ALGO, password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_{PBKDF2_ALGO}${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if not password or not stored:
        return False
    try:
        algo_tag, iters_s, salt_hex, hash_hex = stored.split("$", 3)
    except ValueError:
        return False
    if algo_tag != f"pbkdf2_{PBKDF2_ALGO}":
        return False
    try:
        iters = int(iters_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except Exception:
        return False
    dk = hashlib.pbkdf2_hmac(PBKDF2_ALGO, password.encode("utf-8"), salt, iters)
    return hmac.compare_digest(dk, expected)


# ------------------------------------------------------------------
# User 数据类
# ------------------------------------------------------------------

@dataclass
class User:
    id: int
    username: str
    status: str
    is_admin: bool
    created_at: str
    approved_at: str | None
    approved_by: int | None
    note: str | None
    last_active_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> User:
        # 兼容:老 schema 可能没有 last_active_at 列
        try:
            last_active = row["last_active_at"]
        except (IndexError, KeyError):
            last_active = None
        return cls(
            id=int(row["id"]),
            username=row["username"],
            status=row["status"],
            is_admin=bool(row["is_admin"]),
            created_at=row["created_at"],
            approved_at=row["approved_at"],
            approved_by=row["approved_by"],
            note=row["note"],
            last_active_at=last_active,
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "status": self.status,
            "is_admin": self.is_admin,
            "created_at": self.created_at,
            "approved_at": self.approved_at,
            "approved_by": self.approved_by,
            "note": self.note,
            "last_active_at": self.last_active_at,
        }


# ------------------------------------------------------------------
# 用户查询
# ------------------------------------------------------------------

_DB_SINGLETON: UsersDB | None = None


def init_users_db(db_path: str | Path) -> UsersDB:
    global _DB_SINGLETON
    _DB_SINGLETON = UsersDB(Path(db_path))
    return _DB_SINGLETON


def get_users_db() -> UsersDB:
    if _DB_SINGLETON is None:
        raise RuntimeError("users db 未初始化;请在应用启动时调用 init_users_db(path)")
    return _DB_SINGLETON


def get_user_by_id(uid: int) -> User | None:
    rows = get_users_db().execute("SELECT * FROM t_users WHERE id=?", (uid,))
    return User.from_row(rows[0]) if rows else None


def get_user_by_username(name: str) -> User | None:
    rows = get_users_db().execute("SELECT * FROM t_users WHERE username=?", (name,))
    return User.from_row(rows[0]) if rows else None


def count_admins(exclude_id: int | None = None) -> int:
    if exclude_id is None:
        rows = get_users_db().execute(
            "SELECT COUNT(*) AS n FROM t_users WHERE is_admin=1 AND status=?",
            (STATUS_APPROVED,),
        )
    else:
        rows = get_users_db().execute(
            "SELECT COUNT(*) AS n FROM t_users WHERE is_admin=1 AND status=? AND id<>?",
            (STATUS_APPROVED, exclude_id),
        )
    return int(rows[0]["n"]) if rows else 0


# ------------------------------------------------------------------
# Session 管理
# ------------------------------------------------------------------

@dataclass
class Session:
    session_id: str
    user_id: int
    created_at: str
    expires_at: str
    last_seen_at: str


def create_session(user_id: int, ip: str = "", ua: str = "") -> Session:
    sid = secrets.token_urlsafe(32)
    now = _now_utc()
    expires = now + timedelta(seconds=SESSION_TTL_SECONDS)
    get_users_db().execute(
        """INSERT INTO t_sessions
              (session_id, user_id, created_at, expires_at, last_seen_at, ip, ua)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (sid, user_id, _iso(now), _iso(expires), _iso(now), ip[:64], ua[:256]),
    )
    return Session(
        session_id=sid,
        user_id=user_id,
        created_at=_iso(now),
        expires_at=_iso(expires),
        last_seen_at=_iso(now),
    )


def load_session(sid: str) -> tuple[Session, User] | None:
    if not sid:
        return None
    rows = get_users_db().execute(
        """SELECT s.session_id, s.user_id, s.created_at, s.expires_at, s.last_seen_at,
                  u.*
             FROM t_sessions s
             JOIN t_users u ON u.id = s.user_id
            WHERE s.session_id = ?""",
        (sid,),
    )
    if not rows:
        return None
    row = rows[0]
    # 过期直接拒绝并顺手清理
    expires = _parse_iso(row["expires_at"])
    if expires <= _now_utc():
        delete_session(sid)
        return None
    # 状态非 approved 直接拒绝
    if row["status"] != STATUS_APPROVED:
        return None
    session = Session(
        session_id=row["session_id"],
        user_id=int(row["user_id"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        last_seen_at=row["last_seen_at"],
    )
    user = User.from_row(row)
    return session, user


def touch_session_if_needed(session: Session) -> Session:
    """滑动续期 + last_seen 更新。为了减少写压力:
    - 剩余 > SLIDE_RENEW_WHEN_LEFT_SECONDS 时只在 last_seen 已 stale 超过
      SESSION_TOUCH_MIN_INTERVAL 才写(默认 60s),不写就直接返回内存对象。
    - 否则(剩余 <= 阈值)一定写,把 expires_at 顺延到 now + TTL。
    """
    expires = _parse_iso(session.expires_at)
    now = _now_utc()
    remaining = (expires - now).total_seconds()
    if remaining <= 0:
        return session
    if remaining > SLIDE_RENEW_WHEN_LEFT_SECONDS:
        # 节流:同一 session 60s 内的多次访问不重复写 last_seen_at
        last_seen = _parse_iso(session.last_seen_at)
        if (now - last_seen).total_seconds() < SESSION_TOUCH_MIN_INTERVAL:
            return session
        get_users_db().execute(
            "UPDATE t_sessions SET last_seen_at=? WHERE session_id=?",
            (_iso(now), session.session_id),
        )
        session.last_seen_at = _iso(now)
        return session
    new_expires = now + timedelta(seconds=SESSION_TTL_SECONDS)
    get_users_db().execute(
        "UPDATE t_sessions SET expires_at=?, last_seen_at=? WHERE session_id=?",
        (_iso(new_expires), _iso(now), session.session_id),
    )
    session.expires_at = _iso(new_expires)
    session.last_seen_at = _iso(now)
    return session


def delete_session(sid: str) -> None:
    if not sid:
        return
    get_users_db().execute("DELETE FROM t_sessions WHERE session_id=?", (sid,))


def delete_sessions_for_user(uid: int) -> int:
    rows = get_users_db().execute(
        "SELECT COUNT(*) AS n FROM t_sessions WHERE user_id=?", (uid,)
    )
    n = int(rows[0]["n"]) if rows else 0
    get_users_db().execute("DELETE FROM t_sessions WHERE user_id=?", (uid,))
    return n


def gc_expired_sessions() -> int:
    now_iso = _iso(_now_utc())
    rows = get_users_db().execute(
        "SELECT COUNT(*) AS n FROM t_sessions WHERE expires_at <= ?", (now_iso,)
    )
    n = int(rows[0]["n"]) if rows else 0
    get_users_db().execute("DELETE FROM t_sessions WHERE expires_at <= ?", (now_iso,))
    return n


# ------------------------------------------------------------------
# 活跃度追踪(DAU / 每用户最后活跃时间)
# ------------------------------------------------------------------

# {user_id: (last_write_epoch, last_date_local)} — 内存节流,避免每请求都写库
_activity_last_write: dict[int, tuple[float, str]] = {}
_activity_lock = threading.Lock()


def record_user_activity(user_id: int) -> None:
    """在 require_user 每次成功时调用。
    - 更新 t_users.last_active_at
    - 在 t_user_activity_daily 里 upsert 当日"存在过"行(用于 DAU 判定),
      **不加 hit_count** —— 请求数由 record_business_hit() 显式记录,只统计
      拉取类目结果列表 / 拉取某个 cluster 详情 两类"真正的业务请求"。
    内存节流:同一用户 60s 内的多次调用只写一次;但跨过本地日界一定要写。
    """
    now_utc = _now_utc()
    now_iso = _iso(now_utc)
    today_local = _local_date_from_utc(now_utc).isoformat()
    now_epoch = time.time()

    with _activity_lock:
        prev = _activity_last_write.get(user_id)
        if (prev is not None
                and prev[1] == today_local
                and now_epoch - prev[0] < ACTIVITY_WRITE_THROTTLE_SECONDS):
            return
        _activity_last_write[user_id] = (now_epoch, today_local)

    db = get_users_db()
    db.execute(
        "UPDATE t_users SET last_active_at=? WHERE id=?",
        (now_iso, user_id),
    )
    # 只保证当天有一行(用于 DAU),hit_count 保持不变
    db.execute(
        """INSERT INTO t_user_activity_daily
             (date_local, user_id, hit_count, first_seen, last_seen)
           VALUES (?, ?, 0, ?, ?)
           ON CONFLICT(date_local, user_id) DO UPDATE SET
             last_seen = excluded.last_seen""",
        (today_local, user_id, now_iso, now_iso),
    )


def record_business_hit(user_id: int) -> None:
    """记录一次业务请求命中,hit_count += 1。
    调用点:
      - GET /api/clusters(拉取类目结果列表)
      - GET /api/cluster/{cluster_id}(拉取某个簇详情)
    不做节流:每次 API 请求都算一次,便于观察真实使用强度。
    """
    now_utc = _now_utc()
    now_iso = _iso(now_utc)
    today_local = _local_date_from_utc(now_utc).isoformat()
    get_users_db().execute(
        """INSERT INTO t_user_activity_daily
             (date_local, user_id, hit_count, first_seen, last_seen)
           VALUES (?, ?, 1, ?, ?)
           ON CONFLICT(date_local, user_id) DO UPDATE SET
             hit_count = hit_count + 1,
             last_seen = excluded.last_seen""",
        (today_local, user_id, now_iso, now_iso),
    )


# ------------------------------------------------------------------
# 用户行为事件(单击爆款簇 / 触发生图 等)
# ------------------------------------------------------------------

# 允许的事件类型;新增类型时在这里登记 + 前端/业务层可选择性上报
EVENT_PAGE_VIEW      = "page_view"        # HTML 页面访问（中间件记）
EVENT_SESSION_CREATE = "session_create"   # 新建会话
EVENT_CHAT_SEND      = "chat_send"        # 发送对话消息（触发 agent 编排）
EVENT_IMAGE_GEN      = "image_gen"        # 生图（image_generate / edit_image）
EVENT_SKILL_RUN      = "skill_run"        # run_skill_script 执行 skill 脚本
EVENT_DELIVER        = "deliver"          # open_result_view 交付终版
EVENT_SHARE_VIEW     = "share_view"       # 打开分享链接
ALLOWED_EVENT_TYPES = {EVENT_PAGE_VIEW, EVENT_SESSION_CREATE, EVENT_CHAT_SEND,
                       EVENT_IMAGE_GEN, EVENT_SKILL_RUN, EVENT_DELIVER, EVENT_SHARE_VIEW}
# admin 页展示用的中文标签
EVENT_TYPE_LABELS = {
    EVENT_PAGE_VIEW: "页面访问", EVENT_SESSION_CREATE: "新建会话",
    EVENT_CHAT_SEND: "发送消息", EVENT_IMAGE_GEN: "生图",
    EVENT_SKILL_RUN: "Skill 执行", EVENT_DELIVER: "交付产物",
    EVENT_SHARE_VIEW: "分享浏览",
}


def record_event(user_id: int,
                 event_type: str,
                 cluster_id: str | None = None,     # 通用 ref1：如 session_id / skill 名
                 example_key: str | None = None,   # 通用 ref2：如 script 名 / 产物名
                 knowledge_version: str | None = None,
                 extra: dict[str, Any] | str | None = None,
                 ip: str = "",
                 ua: str = "") -> int:
    """写一条行为事件。返回自增 id。事件类型未在白名单里会抛 ValueError,由调用方决定 4xx。"""
    if event_type not in ALLOWED_EVENT_TYPES:
        raise ValueError(f"unknown event type: {event_type}")
    extra_txt: str | None = None
    if extra is not None:
        if isinstance(extra, str):
            extra_txt = extra[:2000]
        else:
            try:
                import json as _json
                extra_txt = _json.dumps(extra, ensure_ascii=False)[:2000]
            except Exception:
                extra_txt = None
    now_iso = _iso(_now_utc())
    return get_users_db().execute_returning_lastid(
        """INSERT INTO t_user_events
             (user_id, event_type, cluster_id, example_key, knowledge_version,
              extra, created_at, ip, ua)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, event_type,
         (cluster_id or None), (example_key or None), (knowledge_version or None),
         extra_txt, now_iso, (ip or "")[:64], (ua or "")[:256]),
    )


# ------------------------------------------------------------------
# 业务层按用户名打点（platform_tools / chat 路由用）
# ------------------------------------------------------------------

def record_event_for_username(username: str, event_type: str,
                              ref: str | None = None,
                              extra: dict[str, Any] | str | None = None,
                              ip: str = "", ua: str = "") -> int | None:
    """按 username 记行为事件（如 image_gen / skill_run）。用户不存在或任何
    异常都静默（业务链路绝不因打点失败而中断）。返回 event_id 或 None。"""
    try:
        user = get_user_by_username(username or "")
        if not user:
            return None
        return record_event(user_id=user.id, event_type=event_type,
                            cluster_id=ref, extra=extra, ip=ip, ua=ua)
    except Exception:
        return None


def record_business_hit_for_username(username: str) -> None:
    """按 username 记一次业务请求命中（hit_count+1）；失败静默。"""
    try:
        user = get_user_by_username(username or "")
        if user:
            record_business_hit(user.id)
    except Exception:
        pass


# ------------------------------------------------------------------
# Cookie 辅助
# ------------------------------------------------------------------

def _cookie_secure_flag(request: Request | None = None) -> bool:
    raw = os.environ.get("AUTH_COOKIE_SECURE", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    if request is not None:
        forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if forwarded:
            return forwarded == "https"
        if request.url.scheme == "https":
            return True
    return False


def set_session_cookie(
    response: Response,
    sid: str,
    max_age: int,
    request: Request | None = None,
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=sid,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure_flag(request),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")


# ------------------------------------------------------------------
# Dependency & middleware helpers
# ------------------------------------------------------------------

def _extract_sid(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE_NAME, "") or ""


def _extract_sid_from_cookie(request):
    return _extract_sid(request)


# ------------------------------------------------------------------
# API Key auth (`X-API-Key: acb_xxxxx` or `Authorization: Bearer acb_xxxxx`)
# ------------------------------------------------------------------
API_KEY_SCHEME = "acb_"
API_KEY_PREFIX_LEN = 8
API_KEY_SECRET_BYTES = 24


def _hash_api_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """返回 (full_key, prefix, hash)。full_key 只给调用方看一次；prefix/hash 入库。"""
    body = secrets.token_urlsafe(API_KEY_SECRET_BYTES)
    full = API_KEY_SCHEME + body
    prefix = body[:API_KEY_PREFIX_LEN]
    return full, prefix, _hash_api_key(full)


def _extract_api_key(request: Request) -> str:
    k = (request.headers.get("x-api-key") or request.headers.get("X-API-Key") or "").strip()
    if k:
        return k
    auth = (request.headers.get("authorization") or "").strip()
    if len(auth) > 7 and auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return ""


def _touch_api_key_last_used(key_id: int) -> None:
    """每次 API key 命中都 +1 并刷 last_used_at。
    放弃早期的 60s 节流：use_count 准确性 > 极小的写放大（SQLite 单行 UPDATE 在当前
    QPS 下成本可忽略；节流会丢计数）。"""
    try:
        get_users_db().execute(
            "UPDATE t_api_keys "
            "   SET use_count = use_count + 1, last_used_at = ? "
            " WHERE id = ?",
            (_iso(_now_utc()), key_id),
        )
    except Exception:
        pass


def _resolve_api_key_user(request: Request) -> User | None:
    raw = _extract_api_key(request)
    if not raw or not raw.startswith(API_KEY_SCHEME):
        return None
    body = raw[len(API_KEY_SCHEME):]
    if len(body) < API_KEY_PREFIX_LEN:
        return None
    prefix = body[:API_KEY_PREFIX_LEN]
    h = _hash_api_key(raw)
    rows = get_users_db().execute(
        """SELECT id, user_id, expires_at
             FROM t_api_keys
            WHERE key_prefix=? AND revoked_at IS NULL AND key_hash=?""",
        (prefix, h),
    )
    if not rows:
        return None
    row = rows[0]
    exp = row["expires_at"]
    if exp and exp <= _iso(_now_utc()):
        return None
    user = get_user_by_id(int(row["user_id"]))
    if not user or user.status != STATUS_APPROVED:
        return None
    _touch_api_key_last_used(int(row["id"]))
    return user


def resolve_cookie_user(request: Request) -> User | None:
    """Resolve authenticated user from local session cookie."""
    sid = _extract_sid(request)
    if not sid:
        return None
    result = load_session(sid)
    if not result:
        return None
    _, user = result
    return user


def auth_disabled() -> bool:
    """Single-user no-login mode (default enabled: AUTH_DISABLED=1).

    Set AUTH_DISABLED=0 to enable local username/password authentication.
    """
    raw = os.environ.get("AUTH_DISABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _synthetic_user() -> User:
    """Synthetic local user when AUTH_DISABLED=1."""
    return User(
        id=0,
        username=os.environ.get("AUTH_DISABLED_USERNAME", "").strip() or "default",
        status="approved",
        is_admin=os.environ.get("AUTH_DISABLED_ADMIN", "1").strip().lower()
        not in ("0", "false", "no", "off"),
        created_at="",
        approved_at=None,
        approved_by=None,
        note="AUTH_DISABLED synthetic user",
    )


def resolve_user_from_request(request: Request) -> User | None:
    """Unified auth resolution: AUTH_DISABLED -> API Key -> session cookie."""
    if auth_disabled():
        return _synthetic_user()
    api_user = _resolve_api_key_user(request)
    if api_user:
        return api_user
    return resolve_cookie_user(request)


def validate_session_from_cookie(request: Request) -> User | None:
    return resolve_user_from_request(request)


def require_user(request: Request) -> User:
    user = resolve_user_from_request(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="未登录或会话已过期",
            headers={"X-Auth-Hint": "cookie"},
        )
    try:
        record_user_activity(user.id)
    except Exception:
        pass
    return user


def require_admin(request: Request) -> User:
    user = resolve_user_from_request(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="未登录或会话已过期",
            headers={"X-Auth-Hint": "cookie"},
        )
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="需要管理员权限")
    try:
        record_user_activity(user.id)
    except Exception:
        pass
    return user


# ------------------------------------------------------------------
# Pydantic 请求体
# ------------------------------------------------------------------

class LoginReq(BaseModel):
    username: str = Field(..., min_length=1, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


class ChangePwReq(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


class RejectReq(BaseModel):
    note: str | None = Field(None, max_length=500)


class SetAdminReq(BaseModel):
    is_admin: bool


class EventTrackReq(BaseModel):
    type: str = Field(..., max_length=32)
    cluster_id: str | None = Field(None, max_length=256)
    example_key: str | None = Field(None, max_length=128)
    knowledge_version: str | None = Field(None, max_length=64)
    extra: dict | None = None


class ApiKeyCreateReq(BaseModel):
    name:         str = Field(..., min_length=1, max_length=120, description="备注名，如 'planning-pipeline'")
    user_id:      int | None = Field(None, description="绑定的 user_id；留空=绑定当前 admin 自己")
    expires_days: int | None = Field(None, ge=1, le=3650, description="自今日起 N 天后过期；留空=不过期")


# ------------------------------------------------------------------
# 路由:auth
# ------------------------------------------------------------------

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])


def _validate_username(name: str) -> str:
    name = (name or "").strip()
    if not USERNAME_RE.match(name):
        raise HTTPException(400, "用户名仅允许 3-32 位字母/数字/. _ - ,请检查格式")
    return name


# Local username/password login (admin creates/manages accounts when AUTH_DISABLED=0)

@auth_router.post("/login")
def login(body: LoginReq, request: Request, response: Response) -> dict[str, Any]:
    user = get_user_by_username(body.username.strip())
    # 用统一错误信息,避免枚举用户名
    fail = HTTPException(401, "用户名或密码错误")
    if not user:
        raise fail
    row = get_users_db().execute(
        "SELECT password_hash FROM t_users WHERE id=?", (user.id,)
    )
    if not row or not verify_password(body.password, row[0]["password_hash"]):
        raise fail
    if user.status == STATUS_PENDING:
        raise HTTPException(403, "账户待管理员审批,请稍后再试")
    if user.status == STATUS_REJECTED:
        raise HTTPException(403, "注册申请已被拒绝")
    if user.status == STATUS_DISABLED:
        raise HTTPException(403, "账户已被禁用,请联系管理员")
    if user.status != STATUS_APPROVED:
        raise HTTPException(403, f"账户状态异常: {user.status}")

    ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    session = create_session(user.id, ip=ip, ua=ua)
    set_session_cookie(response, session.session_id, SESSION_TTL_SECONDS, request=request)
    return {
        "ok": True,
        "user": user.public_dict(),
        "expires_at": session.expires_at,
    }


@auth_router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    sid = _extract_sid(request)
    if sid:
        delete_session(sid)
    clear_session_cookie(response)
    return {"ok": True}


@auth_router.get("/me")
def me(user: User = Depends(require_user)) -> dict[str, Any]:
    return {"ok": True, "user": user.public_dict()}


@auth_router.post("/change_password")
def change_password(body: ChangePwReq,
                    request: Request,
                    response: Response,
                    user: User = Depends(require_user)) -> dict[str, Any]:
    row = get_users_db().execute(
        "SELECT password_hash FROM t_users WHERE id=?", (user.id,)
    )
    if not row or not verify_password(body.old_password, row[0]["password_hash"]):
        raise HTTPException(401, "原密码不正确")
    new_hash = hash_password(body.new_password)
    get_users_db().execute(
        "UPDATE t_users SET password_hash=? WHERE id=?", (new_hash, user.id)
    )
    # 出于安全,踢掉除当前之外的所有 session
    sid = _extract_sid(request)
    get_users_db().execute(
        "DELETE FROM t_sessions WHERE user_id=? AND session_id<>?", (user.id, sid)
    )
    return {"ok": True, "message": "密码已更新,其他设备已退出"}


# ------------------------------------------------------------------
# 路由:events(所有登录用户可上报;由 require_user 保护)
# ------------------------------------------------------------------

events_router = APIRouter(prefix="/api/events", tags=["events"])


@events_router.post("/track")
def track_event(body: EventTrackReq,
                request: Request,
                user: User = Depends(require_user)) -> dict[str, Any]:
    """前端 fire-and-forget 上报用户行为。
    目前允许类型:cluster_view、replicate_gen。extra 可携带任意 JSON,长度上限 2000。"""
    ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    try:
        event_id = record_event(
            user_id=user.id,
            event_type=body.type,
            cluster_id=body.cluster_id,
            example_key=body.example_key,
            knowledge_version=body.knowledge_version,
            extra=body.extra,
            ip=ip,
            ua=ua,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "event_id": event_id}


# ------------------------------------------------------------------
# 路由:admin
# ------------------------------------------------------------------

admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


@admin_router.get("/users")
def list_users(status: str = "",
               limit: int = 100,
               offset: int = 0,
               admin: User = Depends(require_admin)) -> dict[str, Any]:
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    db = get_users_db()

    # 计数汇总(总是四个状态都返回)
    agg_rows = db.execute(
        "SELECT status, COUNT(*) AS n FROM t_users GROUP BY status"
    )
    counts = {s: 0 for s in _VALID_STATUSES}
    for r in agg_rows:
        if r["status"] in counts:
            counts[r["status"]] = int(r["n"])
    counts["total"] = sum(counts[s] for s in _VALID_STATUSES)
    counts["admins"] = int(db.execute(
        "SELECT COUNT(*) AS n FROM t_users WHERE is_admin=1"
    )[0]["n"])

    where = ""
    params: tuple = ()
    if status:
        if status not in _VALID_STATUSES:
            raise HTTPException(400, f"未知 status: {status}")
        where = "WHERE status=?"
        params = (status,)

    total_row = db.execute(f"SELECT COUNT(*) AS n FROM t_users {where}", params)
    total = int(total_row[0]["n"]) if total_row else 0

    rows = db.execute(
        f"""SELECT * FROM t_users {where}
            ORDER BY
              -- 默认：最新活跃时间 DESC，从未活跃过的排最后；同活跃时间按注册时间新→旧
              (last_active_at IS NULL),
              last_active_at DESC,
              id DESC
            LIMIT ? OFFSET ?""",
        params + (limit, offset),
    )
    items = [User.from_row(r).public_dict() for r in rows]

    # 附上 approved_by 用户名(方便前端显示)
    approver_ids = {i["approved_by"] for i in items if i["approved_by"]}
    if approver_ids:
        qmarks = ",".join("?" * len(approver_ids))
        aprv_rows = db.execute(
            f"SELECT id, username FROM t_users WHERE id IN ({qmarks})",
            tuple(approver_ids),
        )
        name_map = {int(r["id"]): r["username"] for r in aprv_rows}
        for it in items:
            it["approved_by_name"] = name_map.get(it["approved_by"], None)

    return {
        "ok": True,
        "counts": counts,
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


@admin_router.get("/stats/activity")
def stats_activity(days: int = 30,
                   top: int = 10,
                   admin: User = Depends(require_admin)) -> dict[str, Any]:
    """整体访问活跃度:
    - today.dau / today.requests:今日 (本地时区) 独立用户数与总请求数
    - wau_7d / mau_30d:滚动 7 / 30 天窗口的 unique users
    - series:最近 N 天(默认 30)每天 {date, dau, requests},缺失日期补零
    - top_users:最近 N 天内活跃度前 K 位 (按 days_active DESC, total_hits DESC)
    """
    days = max(1, min(int(days or 30), 365))
    top = max(1, min(int(top or 10), 100))
    db = get_users_db()

    today_local = _local_today_str()
    start_local = _local_date_str(-(days - 1))     # 含今天,共 N 天
    wau_start   = _local_date_str(-6)              # 含今天,共 7 天
    mau_start   = _local_date_str(-29)             # 含今天,共 30 天

    # DAU/WAU/MAU 口径:只要在 t_user_activity_daily 或 t_user_events 任一张表里
    # 当天(或窗口内)有记录,就算访问过。events.created_at 是 UTC ISO,比较时
    # 换算成"本地日期起始的 UTC 截断"。
    today_start_utc = _local_date_start_utc_iso(today_local)
    wau_start_utc   = _local_date_start_utc_iso(wau_start)
    mau_start_utc   = _local_date_start_utc_iso(mau_start)
    series_start_utc = _local_date_start_utc_iso(start_local)
    tz_mod = f"{LOCAL_TZ_OFFSET_HOURS:+d} hours"

    def _scalar(sql: str, params: tuple = ()) -> int:
        r = db.execute(sql, params)
        return int(r[0][0]) if r else 0

    dau_today = _scalar(
        """SELECT COUNT(*) FROM (
             SELECT user_id FROM t_user_activity_daily WHERE date_local=?
             UNION
             SELECT user_id FROM t_user_events        WHERE created_at >= ?
           )""",
        (today_local, today_start_utc),
    )
    # 请求总数口径:业务 API hit_count + t_user_events 全部事件记录(page_view / cluster_view / replicate_gen)
    hits_today = _scalar(
        """SELECT
             (SELECT COALESCE(SUM(hit_count), 0) FROM t_user_activity_daily WHERE date_local=?)
           + (SELECT COUNT(*) FROM t_user_events WHERE created_at >= ?)""",
        (today_local, today_start_utc),
    )
    wau_7 = _scalar(
        """SELECT COUNT(*) FROM (
             SELECT user_id FROM t_user_activity_daily WHERE date_local >= ?
             UNION
             SELECT user_id FROM t_user_events        WHERE created_at >= ?
           )""",
        (wau_start, wau_start_utc),
    )
    mau_30 = _scalar(
        """SELECT COUNT(*) FROM (
             SELECT user_id FROM t_user_activity_daily WHERE date_local >= ?
             UNION
             SELECT user_id FROM t_user_events        WHERE created_at >= ?
           )""",
        (mau_start, mau_start_utc),
    )

    # 每日聚合:dau 按两张表 union 去重;requests = hit_count 累加 + 每条 events 记一次
    rows = db.execute(
        """SELECT d AS date_local,
                  COUNT(DISTINCT user_id) AS dau,
                  COALESCE(SUM(hits), 0)  AS requests
             FROM (
               SELECT date_local AS d, user_id, hit_count AS hits
                 FROM t_user_activity_daily
                WHERE date_local >= ?
               UNION ALL
               SELECT DATE(datetime(created_at, ?)) AS d, user_id, 1 AS hits
                 FROM t_user_events
                WHERE created_at >= ?
             )
            GROUP BY d""",
        (start_local, tz_mod, series_start_utc),
    )
    by_date = {r["date_local"]: {"dau": int(r["dau"]), "requests": int(r["requests"])} for r in rows}

    # 补齐缺失的日期,按日期升序
    today_d = _local_date_from_utc(_now_utc())
    series: list[dict[str, Any]] = []
    for i in range(days - 1, -1, -1):
        d = (today_d - timedelta(days=i)).isoformat()
        v = by_date.get(d, {"dau": 0, "requests": 0})
        series.append({"date": d, "dau": v["dau"], "requests": v["requests"]})

    # token/费用趋势：session_usage 与用户活跃数据分库，按日期合并到同一条 series。
    try:
        from server.agent.session_index import get_index
        usage_rows = get_index().usage_series(days, LOCAL_TZ_OFFSET_HOURS)
    except Exception:
        logger.exception("admin.stats_activity.usage_series_fail")
        usage_rows = []
    usage_by_date = {r.get("date"): r for r in usage_rows if isinstance(r, dict)}
    for row in series:
        u = usage_by_date.get(row["date"]) or {}
        row.update({
            "input_tokens": int(u.get("input_tokens") or 0),
            "output_tokens": int(u.get("output_tokens") or 0),
            "cache_read_tokens": int(u.get("cache_read_tokens") or 0),
            "total_tokens": int(u.get("total_tokens") or 0),
            "cost_cny": float(u.get("cost_cny") or 0.0),
            "cost_usd": float(u.get("cost_usd") or 0.0),
            "cost_complete": int(u.get("cost_complete") or 0),
            "cost_unavailable_calls": int(u.get("cost_unavailable_calls") or 0),
        })

    # Top users (窗口内):与 DAU 口径一致,union 两张表,只在 events 里有记录的用户也算活跃
    top_rows = db.execute(
        """SELECT x.user_id,
                  u.username,
                  u.is_admin,
                  u.status,
                  u.last_active_at,
                  x.days_active,
                  x.total_hits,
                  x.last_seen
             FROM (
               SELECT user_id,
                      COUNT(DISTINCT d) AS days_active,
                      COALESCE(SUM(hits), 0) AS total_hits,
                      MAX(last_seen) AS last_seen
                 FROM (
                   SELECT user_id, date_local AS d, hit_count AS hits, last_seen
                     FROM t_user_activity_daily
                    WHERE date_local >= ?
                   UNION ALL
                   SELECT user_id, DATE(datetime(created_at, ?)) AS d, 1 AS hits,
                          created_at AS last_seen
                     FROM t_user_events
                    WHERE created_at >= ?
                 )
                GROUP BY user_id
             ) x
             LEFT JOIN t_users u ON u.id = x.user_id
            ORDER BY x.last_seen DESC, x.days_active DESC, x.total_hits DESC
            LIMIT ?""",
        (start_local, tz_mod, series_start_utc, top),
    )
    top_users = [{
        "user_id": int(r["user_id"]),
        "username": r["username"] or f"#{r['user_id']}",
        "is_admin": bool(r["is_admin"]) if r["is_admin"] is not None else False,
        "status": r["status"] or "",
        "days_active": int(r["days_active"]),
        "total_hits": int(r["total_hits"]),
        # 优先用窗口内 union 得到的 last_seen(含 events);t_users.last_active_at 对老数据
        # 可能停留在中间件修复前,会偏旧
        "last_active_at": r["last_seen"] or r["last_active_at"],
    } for r in top_rows]

    return {
        "ok": True,
        "generated_at": _iso(_now_utc()),
        "local_tz_offset_hours": LOCAL_TZ_OFFSET_HOURS,
        "window_days": days,
        "today": {
            "date": today_local,
            "dau": dau_today,
            "requests": hits_today,
            "total_tokens": int((usage_by_date.get(today_local) or {}).get("total_tokens") or 0),
            "cost_cny": float((usage_by_date.get(today_local) or {}).get("cost_cny") or 0.0),
            "cost_usd": float((usage_by_date.get(today_local) or {}).get("cost_usd") or 0.0),
            "cost_complete": int((usage_by_date.get(today_local) or {}).get("cost_complete") or 0),
        },
        "wau_7d": wau_7,
        "mau_30d": mau_30,
        "series": series,
        "top_users": top_users,
    }


@admin_router.get("/stats/usage")
def stats_usage(date_from: str = Query("", alias="from"),
                date_to: str = Query("", alias="to"),
                granularity: str = "month",
                admin: User = Depends(require_admin)) -> dict[str, Any]:
    """用户级消费统计：会话数 / 请求数 / model 调用 / token / 金额，按月或按日聚合。

    参数：
      - from / to：本地日期（YYYY-MM-DD），闭区间；缺省按月看最近 6 个月、按日看最近 30 天
      - granularity：month（默认）| day
    数据来源：
      - chat_sessions / session_usage（session_index.db）：会话与模型 token/费用
      - t_user_events(chat_send)（users.db）：请求数
    金额按 session_usage.token_details 里记录的价格（model_pricing.json 计算，可重算）。
    """
    gran = "day" if str(granularity or "").lower() == "day" else "month"
    today_local = _local_date_from_utc(_now_utc())

    def _first_day_months_ago(months: int) -> date:
        y, m = today_local.year, today_local.month - months
        while m <= 0:
            m += 12
            y -= 1
        return date(y, m, 1)

    try:
        d_to = date.fromisoformat(date_to) if date_to else today_local
        if date_from:
            d_from = date.fromisoformat(date_from)
        else:
            d_from = (_first_day_months_ago(5) if gran == "month"
                      else today_local - timedelta(days=29))
    except ValueError as exc:
        raise HTTPException(400, f"日期格式应为 YYYY-MM-DD：{exc}") from exc
    if d_from > d_to:
        raise HTTPException(400, "from 不能晚于 to")
    if (d_to - d_from).days > 731:
        raise HTTPException(400, "时间跨度最多 731 天")

    tz = timezone(timedelta(hours=LOCAL_TZ_OFFSET_HOURS))
    start_ts = datetime(d_from.year, d_from.month, d_from.day, tzinfo=tz).timestamp()
    end_ts = datetime(d_to.year, d_to.month, d_to.day, tzinfo=tz).timestamp() + 86400

    def period_key(ts: float) -> str:
        d = datetime.fromtimestamp(float(ts), tz)
        return d.strftime("%Y-%m-%d") if gran == "day" else d.strftime("%Y-%m")

    # 时段列表（含空时段），前端表格按这个顺序展示
    periods: list[str] = []
    cursor = date(d_from.year, d_from.month, 1) if gran == "month" else d_from
    while cursor <= d_to:
        periods.append(cursor.strftime("%Y-%m") if gran == "month" else cursor.isoformat())
        if gran == "month":
            y, m = cursor.year, cursor.month + 1
            if m > 12:
                y, m = y + 1, 1
            cursor = date(y, m, 1)
        else:
            cursor += timedelta(days=1)

    def blank() -> dict[str, Any]:
        return {
            "sessions_created": 0, "sessions_active": 0,
            "sessions_with_usage": 0, "chat_requests": 0, "calls": 0,
            "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "total_tokens": 0,
            "cost_cny": 0.0, "cost_usd": 0.0,
            "cost_unavailable_calls": 0, "cost_complete": 0,
        }

    try:
        from server.agent.session_index import get_index
        usage_users = get_index().usage_report(
            start_ts=start_ts, end_ts=end_ts, granularity=gran,
            tz_offset_hours=LOCAL_TZ_OFFSET_HOURS)
    except Exception:
        logger.exception("admin.stats_usage.usage_report_fail")
        usage_users = {}

    # 请求数（chat_send）：按用户名合并；session_usage.user_id 也是用户名
    # 测试模式 AUTH_DISABLED 不初始化 users.db，此时只返回模型用量（请求数为 0）
    auth_meta: dict[str, dict[str, Any]] = {}
    ev_rows = []
    try:
        db = get_users_db()
    except Exception:
        db = None
        logger.warning("admin.stats_usage.users_db_unavailable")
    start_utc = datetime.fromtimestamp(start_ts, UTC)
    end_utc = datetime.fromtimestamp(end_ts, UTC)
    if db is not None:
        try:
            ev_rows = db.execute(
                """SELECT e.user_id, e.created_at, u.username, u.is_admin, u.status
                     FROM t_user_events e
                     LEFT JOIN t_users u ON u.id = e.user_id
                    WHERE e.event_type = ? AND e.created_at >= ? AND e.created_at < ?""",
                (EVENT_CHAT_SEND, _iso(start_utc), _iso(end_utc)),
            )
        except Exception:
            logger.exception("admin.stats_usage.events_fail")
            ev_rows = []
    for row in ev_rows:
        username = (row["username"] or "").strip()
        key = username or f"#{row['user_id']}"
        if username:
            auth_meta[username] = {
                "auth_user_id": int(row["user_id"]),
                "is_admin": bool(row["is_admin"]),
                "status": row["status"] or "",
            }
        user = usage_users.setdefault(key, {"totals": blank(), "periods": {}})
        if "chat_requests" not in (user.get("totals") or {}):
            user.setdefault("totals", {})["chat_requests"] = 0
        if not isinstance(user.get("periods"), dict):
            user["periods"] = {}
        ts = _parse_iso(row["created_at"]).timestamp()
        p = period_key(ts)
        user["totals"]["chat_requests"] += 1
        b = user["periods"].setdefault(p, blank())
        b["chat_requests"] = int(b.get("chat_requests") or 0) + 1

    # 合并出统一用户视图：只返回有数据的时段（前端缺省按 0 处理），避免按日查询时
    # 用户数 × 天数 造成响应膨胀。
    users: list[dict[str, Any]] = []
    for key, data in usage_users.items():
        totals = blank()
        totals.update(data.get("totals") or {})
        per = {}
        for p, raw in (data.get("periods") or {}).items():
            b = blank()
            b.update(raw or {})
            b["cost_cny"] = round(float(b.get("cost_cny") or 0.0), 8)
            b["cost_usd"] = round(float(b.get("cost_usd") or 0.0), 8)
            b["cost_complete"] = int(bool(b.get("calls")) and not b.get("cost_unavailable_calls"))
            per[p] = b
        totals["cost_cny"] = round(float(totals.get("cost_cny") or 0.0), 8)
        totals["cost_usd"] = round(float(totals.get("cost_usd") or 0.0), 8)
        totals["cost_complete"] = int(bool(totals.get("calls"))
                                      and not totals.get("cost_unavailable_calls"))
        meta = auth_meta.get(key, {})
        users.append({
            "user_key": key,
            "username": key,
            "auth_user_id": meta.get("auth_user_id"),
            "is_admin": bool(meta.get("is_admin")),
            "status": meta.get("status") or "",
            "totals": totals,
            "periods": per,
        })

    users.sort(key=lambda u: (
        -float(u["totals"].get("cost_cny") or 0.0),
        -int(u["totals"].get("total_tokens") or 0),
        u["user_key"],
    ))

    # 分时段汇总
    period_totals: list[dict[str, Any]] = []
    for p in periods:
        acc = blank()
        active_users = 0
        for u in users:
            b = u["periods"].get(p) or {}
            touched = any(int(b.get(k) or 0) > 0 for k in
                          ("sessions_created", "sessions_active", "chat_requests", "calls"))
            if not touched:
                continue
            active_users += 1
            for k in ("sessions_created", "sessions_active", "sessions_with_usage",
                      "chat_requests", "calls", "input_tokens", "output_tokens",
                      "cache_read_tokens", "total_tokens", "cost_unavailable_calls"):
                acc[k] += int(b.get(k) or 0)
            acc["cost_cny"] += float(b.get("cost_cny") or 0.0)
            acc["cost_usd"] += float(b.get("cost_usd") or 0.0)
        acc["period"] = p
        acc["users"] = active_users
        acc["cost_cny"] = round(acc["cost_cny"], 8)
        acc["cost_usd"] = round(acc["cost_usd"], 8)
        acc["cost_complete"] = int(bool(acc["calls"]) and not acc["cost_unavailable_calls"])
        period_totals.append(acc)

    totals = blank()
    for u in users:
        for k in ("sessions_created", "sessions_active", "sessions_with_usage",
                  "chat_requests", "calls", "input_tokens", "output_tokens",
                  "cache_read_tokens", "total_tokens", "cost_unavailable_calls"):
            totals[k] += int((u["totals"] or {}).get(k) or 0)
        totals["cost_cny"] += float((u["totals"] or {}).get("cost_cny") or 0.0)
        totals["cost_usd"] += float((u["totals"] or {}).get("cost_usd") or 0.0)
    totals["users"] = sum(1 for u in users if any(
        int((u["totals"] or {}).get(k) or 0) > 0 for k in
        ("sessions_created", "sessions_active", "chat_requests", "calls")))
    totals["cost_cny"] = round(totals["cost_cny"], 8)
    totals["cost_usd"] = round(totals["cost_usd"], 8)
    totals["cost_complete"] = int(bool(totals["calls"]) and not totals["cost_unavailable_calls"])

    return {
        "ok": True,
        "from": d_from.isoformat(),
        "to": d_to.isoformat(),
        "granularity": gran,
        "local_tz_offset_hours": LOCAL_TZ_OFFSET_HOURS,
        "periods": periods,
        "totals": totals,
        "period_totals": period_totals,
        "users": users,
    }


@admin_router.get("/events")
def list_events(type: str = "",
                user_id: int = 0,
                cluster_id: str = "",
                days: int = 7,
                limit: int = 50,
                offset: int = 0,
                admin: User = Depends(require_admin)) -> dict[str, Any]:
    """用户行为事件明细。默认返回最近 7 天,可按类型/用户/cluster 过滤。
    counts_by_type / counts_by_user 是"窗口内、忽略当前 filter"的整体分布,便于展示概览。"""
    days = max(1, min(int(days or 7), 365))
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))
    since_utc = _iso(_now_utc() - timedelta(days=days))
    db = get_users_db()

    # 概览:窗口内按 type / 按 user 汇总(不受 filter 影响)
    type_rows = db.execute(
        """SELECT event_type, COUNT(*) AS n
             FROM t_user_events WHERE created_at >= ?
            GROUP BY event_type""",
        (since_utc,),
    )
    counts_by_type = {t: 0 for t in ALLOWED_EVENT_TYPES}
    for r in type_rows:
        counts_by_type[r["event_type"]] = int(r["n"])
    counts_by_type["total"] = sum(counts_by_type[t] for t in ALLOWED_EVENT_TYPES)

    user_rows = db.execute(
        """SELECT e.user_id,
                  u.username,
                  SUM(CASE WHEN e.event_type=? THEN 1 ELSE 0 END) AS chat_sends,
                  SUM(CASE WHEN e.event_type=? THEN 1 ELSE 0 END) AS image_gens,
                  SUM(CASE WHEN e.event_type=? THEN 1 ELSE 0 END) AS skill_runs,
                  MAX(e.created_at)                               AS last_event_at
             FROM t_user_events e
             LEFT JOIN t_users u ON u.id = e.user_id
            WHERE e.created_at >= ?
            GROUP BY e.user_id
            ORDER BY (chat_sends + image_gens + skill_runs) DESC, last_event_at DESC
            LIMIT 20""",
        (EVENT_CHAT_SEND, EVENT_IMAGE_GEN, EVENT_SKILL_RUN, since_utc),
    )
    counts_by_user = [{
        "user_id": int(r["user_id"]),
        "username": r["username"] or f"#{r['user_id']}",
        "chat_sends": int(r["chat_sends"] or 0),
        "image_gens": int(r["image_gens"] or 0),
        "skill_runs": int(r["skill_runs"] or 0),
        "last_event_at": r["last_event_at"],
    } for r in user_rows]

    # 过滤条件
    where = ["e.created_at >= ?"]
    params: list[Any] = [since_utc]
    if type:
        if type not in ALLOWED_EVENT_TYPES:
            raise HTTPException(400, f"unknown event type: {type}")
        where.append("e.event_type = ?")
        params.append(type)
    if user_id:
        where.append("e.user_id = ?")
        params.append(int(user_id))
    if cluster_id:
        where.append("e.cluster_id = ?")
        params.append(cluster_id)
    where_sql = "WHERE " + " AND ".join(where)

    total = int(db.execute(
        f"SELECT COUNT(*) AS n FROM t_user_events e {where_sql}", tuple(params)
    )[0]["n"])

    rows = db.execute(
        f"""SELECT e.id, e.user_id, u.username, u.is_admin,
                   e.event_type, e.cluster_id, e.example_key, e.knowledge_version,
                   e.extra, e.created_at, e.ip
              FROM t_user_events e
              LEFT JOIN t_users u ON u.id = e.user_id
              {where_sql}
             ORDER BY e.created_at DESC, e.id DESC
             LIMIT ? OFFSET ?""",
        tuple(params) + (limit, offset),
    )
    items = [{
        "id": int(r["id"]),
        "user_id": int(r["user_id"]),
        "username": r["username"] or f"#{r['user_id']}",
        "is_admin": bool(r["is_admin"]) if r["is_admin"] is not None else False,
        "event_type": r["event_type"],
        "cluster_id": r["cluster_id"],
        "example_key": r["example_key"],
        "knowledge_version": r["knowledge_version"],
        "extra": r["extra"],
        "created_at": r["created_at"],
        "ip": r["ip"],
    } for r in rows]

    return {
        "ok": True,
        "window_days": days,
        "since": since_utc,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts_by_type": counts_by_type,
        "counts_by_user": counts_by_user,
        "items": items,
    }


def _get_target_user(uid: int) -> User:
    user = get_user_by_id(uid)
    if not user:
        raise HTTPException(404, f"用户不存在: {uid}")
    return user


@admin_router.post("/users/{uid}/approve")
def approve_user(uid: int, admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.status == STATUS_APPROVED:
        return {"ok": True, "user": target.public_dict(), "message": "用户已是 approved,未做更改"}
    get_users_db().execute(
        """UPDATE t_users
              SET status=?, approved_at=?, approved_by=?, note=NULL
            WHERE id=?""",
        (STATUS_APPROVED, _iso(_now_utc()), admin.id, uid),
    )
    return {"ok": True, "user": _get_target_user(uid).public_dict()}


@admin_router.post("/users/{uid}/reject")
def reject_user(uid: int,
                body: RejectReq | None = Body(None),
                admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.is_admin:
        raise HTTPException(400, "不能拒绝管理员账户")
    note = (body.note if body else None) or None
    get_users_db().execute(
        """UPDATE t_users
              SET status=?, approved_at=NULL, approved_by=?, note=?
            WHERE id=?""",
        (STATUS_REJECTED, admin.id, note, uid),
    )
    delete_sessions_for_user(uid)
    return {"ok": True, "user": _get_target_user(uid).public_dict()}


@admin_router.post("/users/{uid}/disable")
def disable_user(uid: int,
                 body: RejectReq | None = Body(None),
                 admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.id == admin.id:
        raise HTTPException(400, "不能禁用自己")
    if target.is_admin and count_admins(exclude_id=target.id) < 1:
        raise HTTPException(400, "禁用后将没有可用管理员,请先设置其他管理员")
    note = (body.note if body else None) or None
    get_users_db().execute(
        "UPDATE t_users SET status=?, note=? WHERE id=?",
        (STATUS_DISABLED, note, uid),
    )
    kicked = delete_sessions_for_user(uid)
    return {"ok": True, "user": _get_target_user(uid).public_dict(), "sessions_killed": kicked}


@admin_router.post("/users/{uid}/enable")
def enable_user(uid: int, admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.status not in (STATUS_DISABLED, STATUS_REJECTED):
        raise HTTPException(400, f"当前 status={target.status},仅 disabled/rejected 可启用")
    get_users_db().execute(
        """UPDATE t_users
              SET status=?, approved_at=COALESCE(approved_at, ?), approved_by=COALESCE(approved_by, ?),
                  note=NULL
            WHERE id=?""",
        (STATUS_APPROVED, _iso(_now_utc()), admin.id, uid),
    )
    return {"ok": True, "user": _get_target_user(uid).public_dict()}


@admin_router.post("/users/{uid}/set_admin")
def set_admin(uid: int,
              body: SetAdminReq,
              admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.id == admin.id and not body.is_admin:
        raise HTTPException(400, "不能取消自己的管理员权限")
    if not body.is_admin and target.is_admin and count_admins(exclude_id=target.id) < 1:
        raise HTTPException(400, "取消后将没有管理员,请先给别人开启管理员")
    if body.is_admin and target.status != STATUS_APPROVED:
        raise HTTPException(400, "只能给 approved 用户设置管理员,请先审批")
    get_users_db().execute(
        "UPDATE t_users SET is_admin=? WHERE id=?",
        (1 if body.is_admin else 0, uid),
    )
    return {"ok": True, "user": _get_target_user(uid).public_dict()}


@admin_router.delete("/users/{uid}")
def delete_user(uid: int, admin: User = Depends(require_admin)) -> dict[str, Any]:
    target = _get_target_user(uid)
    if target.id == admin.id:
        raise HTTPException(400, "不能删除自己")
    if target.is_admin and count_admins(exclude_id=target.id) < 1:
        raise HTTPException(400, "删除后将没有管理员,请先设置其他管理员")
    delete_sessions_for_user(uid)
    get_users_db().execute("DELETE FROM t_users WHERE id=?", (uid,))
    return {"ok": True, "deleted_id": uid, "deleted_username": target.username}


# ------------------------------------------------------------------
# 路由:admin · API Key 管理
# ------------------------------------------------------------------

@admin_router.get("/api_keys")
def admin_list_api_keys(
    include_revoked: bool = False,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """列出所有 API Key（不含明文）。默认过滤掉已撤销的；传 include_revoked=true 看全部。"""
    db = get_users_db()
    where = "" if include_revoked else "WHERE ak.revoked_at IS NULL"
    rows = db.execute(
        f"""SELECT ak.id, ak.key_prefix, ak.user_id, u.username,
                   ak.name, ak.created_at, ak.created_by, cu.username AS created_by_name,
                   ak.expires_at, ak.revoked_at, ak.last_used_at, ak.use_count
              FROM t_api_keys ak
         LEFT JOIN t_users u  ON u.id  = ak.user_id
         LEFT JOIN t_users cu ON cu.id = ak.created_by
              {where}
          ORDER BY ak.id DESC"""
    )
    items = [{
        "id":              int(r["id"]),
        "key_prefix":      r["key_prefix"],
        "masked":          f"{API_KEY_SCHEME}{r['key_prefix']}…",
        "user_id":         int(r["user_id"]),
        "username":        r["username"],
        "name":            r["name"],
        "created_at":      r["created_at"],
        "created_by":      int(r["created_by"]),
        "created_by_name": r["created_by_name"],
        "expires_at":      r["expires_at"],
        "revoked_at":      r["revoked_at"],
        "last_used_at":    r["last_used_at"],
        "use_count":       int(r["use_count"] or 0),
    } for r in rows]
    return {"ok": True, "total": len(items), "items": items}


@admin_router.post("/api_keys")
def admin_create_api_key(
    body: ApiKeyCreateReq,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """签发一枚新 API Key。响应里的 `key` 字段是**唯一一次**可见明文，请立刻保存。"""
    bind_uid = int(body.user_id) if body.user_id else admin.id
    bind_user = get_user_by_id(bind_uid)
    if not bind_user:
        raise HTTPException(400, f"user_id 不存在: {bind_uid}")
    if bind_user.status != STATUS_APPROVED:
        raise HTTPException(400, f"user_id={bind_uid} 状态非 approved，不能绑定")

    now = _now_utc()
    expires_at = None
    if body.expires_days:
        expires_at = _iso(now + timedelta(days=int(body.expires_days)))

    full_key, prefix, h = generate_api_key()
    db = get_users_db()
    new_id = db.execute_returning_lastid(
        """INSERT INTO t_api_keys
             (key_prefix, key_hash, user_id, name,
              created_at, created_by, expires_at, revoked_at, last_used_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)""",
        (prefix, h, bind_uid, body.name.strip(),
         _iso(now), admin.id, expires_at),
    )
    return {
        "ok":            True,
        "id":            new_id,
        "key":           full_key,             # 明文 · 只此一次
        "key_prefix":    prefix,
        "name":          body.name.strip(),
        "user_id":       bind_uid,
        "username":      bind_user.username,
        "created_at":    _iso(now),
        "created_by":    admin.id,
        "expires_at":    expires_at,
        "warning":       "明文 key 仅本次返回，请立刻保存；之后无法再找回，只能撤销重发。",
    }


@admin_router.post("/api_keys/{key_id}/revoke")
def admin_revoke_api_key(
    key_id: int,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """撤销一枚 API Key（revoked_at 置为当前时间；行不删，便于审计）。"""
    db = get_users_db()
    row = db.execute("SELECT revoked_at FROM t_api_keys WHERE id=?", (int(key_id),))
    if not row:
        raise HTTPException(404, f"API key id={key_id} 不存在")
    if row[0]["revoked_at"]:
        return {"ok": True, "already_revoked": True, "revoked_at": row[0]["revoked_at"]}
    revoked_at = _iso(_now_utc())
    db.execute("UPDATE t_api_keys SET revoked_at=? WHERE id=?", (revoked_at, int(key_id)))
    return {"ok": True, "id": int(key_id), "revoked_at": revoked_at}


# ------------------------------------------------------------------
# 首个管理员初始化
# ------------------------------------------------------------------

def bootstrap_admin(db_path: str | Path, username: str, password: str) -> str:
    """幂等:
    - 若 users 表内已至少存在一个 is_admin=1 且 status=approved 的账户 → 跳过,返回 "skipped"
    - 若同名用户已存在但不是 admin/approved → 提升为 admin+approved,不改密码,返回 "upgraded"
    - 否则创建 status=approved / is_admin=1 的账户,返回 "created"
    """
    db = init_users_db(db_path)
    rows = db.execute(
        "SELECT COUNT(*) AS n FROM t_users WHERE is_admin=1 AND status=?", (STATUS_APPROVED,)
    )
    if rows and int(rows[0]["n"]) > 0:
        return "skipped"
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise SystemExit(f"[bootstrap_admin] 非法用户名: {username!r}")
    existing = db.execute("SELECT id, is_admin, status FROM t_users WHERE username=?", (username,))
    now_iso = _iso(_now_utc())
    if existing:
        uid = int(existing[0]["id"])
        db.execute(
            """UPDATE t_users
                  SET is_admin=1, status=?, approved_at=COALESCE(approved_at, ?), note=NULL
                WHERE id=?""",
            (STATUS_APPROVED, now_iso, uid),
        )
        return "upgraded"
    db.execute_returning_lastid(
        """INSERT INTO t_users
              (username, password_hash, status, is_admin, created_at, approved_at, approved_by, note)
           VALUES (?, ?, ?, 1, ?, ?, NULL, NULL)""",
        (username, hash_password(password), STATUS_APPROVED, now_iso, now_iso),
    )
    return "created"
