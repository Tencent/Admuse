"""热点与派生缓存的双 SQLite 存储引擎（hotspot.db + cache.db）。

架构说明
--------
所有结构化数据、日志、状态指针、派生索引及电商参考图二进制全部收敛于
``datalink.platform_root()`` 下的两个 SQLite 数据库，彻底消除零散文件与锁文件：

1. ``<platform_root>/hotspot.db``（主业务库：体积小、高频读写、便于备份）
   - ``kv_config``        全局键值配置与进度指针（schedule / ticks / latest / progress）
   - ``leases``           跨进程单实例租约锁（替代 .pull.lock / .build.lock 等文件）
   - ``hotspot_days``     每日热点快照元数据（替代 manifest.json）
   - ``hotspot_events``   每日热点事件池（替代 events.jsonl）
   - ``hotspot_analysis`` 可借势判定结果（替代 analysis.jsonl）
   - ``hotspot_mappings`` 类目映射结果（替代 category_map.jsonl）
   - ``hotspot_insights`` 爆点深度解析与 HTML 报告（替代 insight/*.json 与 reports/*.html）
   - ``ecom_days``        每日电商爆款图采集汇总（替代 ecom_daily/*/manifest.json）
   - ``ecom_items``       每日电商爆款商品记录（替代 ecom_daily/*/<platform>.jsonl）
   - ``trend_indexes``    各形态趋势榜单快照索引（替代 trend_daily/<form>/<day>/index.json）
   - ``routine_runs``     例行任务执行台账（替代 hourly_ledger.json）
   - ``routine_logs``     例行与后台日志行（替代 pull.log / judge.log / map.log）

2. ``<platform_root>/cache.db``（缓存与图片库：大体积、可重建、独立清理不影响主库）
   - ``ecom_images``       电商商品图二进制 BLOB（替代 ecom_daily/*/images/<platform>/*）
   - ``vlm_index_meta``    VLM 紧凑索引元数据（支持 sixdim 与 elevendim 两种口径）
   - ``vlm_index_rows``    VLM 逐 creative_id 标签紧凑表
   - ``category_catalog``  各形态叶子类目目录缓存
   - ``category_profiles`` 叶子类目六维画像缓存（替代数千个 JSON 小文件）
   - ``trend_baseline``    爆款库变更集类目对照基准缓存
   - ``map_select_cache``  映射路由/精选 LLM 精确输入哈希缓存（24h TTL）

并发策略：双库均启用 ``WAL`` 模式、``synchronous=NORMAL``、``busy_timeout=30000``。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator

HOTSPOT_DB_NAME = "hotspot.db"
CACHE_DB_NAME = "cache.db"

_DATALINK = None
_INIT_LOCK = threading.Lock()
_INITIALIZED: set[tuple[str, str]] = set()
_LOCAL = threading.local()


# --------------------------------------------------------------------- 路径与连接
def _datalink():
    global _DATALINK
    if _DATALINK is not None:
        return _DATALINK
    import importlib.util

    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "platform_root"):
        _DATALINK = cached
        return cached
    path = Path(__file__).resolve().parent / "datalink.py"
    spec = importlib.util.spec_from_file_location("datalink", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["datalink"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DATALINK = mod
    return mod


def resolve_root(root: Path | str | None = None) -> Path:
    """统一解析平台数据根：显式参数优先（供单测隔离），否则走 ``datalink.platform_root()``。"""
    if root is not None:
        return Path(root).expanduser().resolve()
    return _datalink().platform_root()


_DB_STATE_MIGRATED: set[str] = set()
_DB_STATE_LOCK = threading.Lock()


def _state_db_root() -> Path | None:
    """DB 专用根：优先 ADCREATIVEBUDDY_HOTSPOT_DB_ROOT / HOTSPOT_DB_ROOT，否则 $ADCREATIVEBUDDY_DATA_ROOT/state。"""
    raw = (
        os.environ.get("ADCREATIVEBUDDY_HOTSPOT_DB_ROOT")
        or os.environ.get("HOTSPOT_DB_ROOT")
        or ""
    ).strip()
    if raw:
        return Path(raw).expanduser().resolve()
    data_root = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    if data_root:
        return (Path(data_root).expanduser().resolve() / "state")
    return None


def _migrate_legacy_db(dst: Path, src: Path) -> None:
    """首次切到 state/ 时，把平台目录里的旧 DB 平滑复制过来；不删除旧文件。"""
    key = str(dst)
    with _DB_STATE_LOCK:
        if key in _DB_STATE_MIGRATED:
            return
        _DB_STATE_MIGRATED.add(key)
        if dst.exists() or not src.is_file():
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            import logging
            import shutil
            shutil.copy2(src, dst)
            for suffix in ("-wal", "-shm"):
                side = Path(str(src) + suffix)
                if side.is_file():
                    shutil.copy2(side, Path(str(dst) + suffix))
            logging.getLogger("adcreativebuddy.hotspot").info(
                "hotspot.db_migrated · %s -> %s", src, dst)
        except OSError:
            import logging
            logging.getLogger("adcreativebuddy.hotspot").exception(
                "hotspot.db_migrate_fail · %s -> %s", src, dst)


def db_root(root: Path | str | None = None) -> Path:
    """SQLite 根：显式传入 root 时优先使用该目录；否则使用 HOTSPOT_DB_ROOT / $ADCREATIVEBUDDY_DATA_ROOT/state。"""
    if root is not None:
        return resolve_root(root)
    state = _state_db_root()
    if state is None:
        return resolve_root(None)
    state.mkdir(parents=True, exist_ok=True)
    legacy = resolve_root(None)
    _migrate_legacy_db(state / HOTSPOT_DB_NAME, legacy / HOTSPOT_DB_NAME)
    _migrate_legacy_db(state / CACHE_DB_NAME, legacy / CACHE_DB_NAME)
    return state


def hotspot_db_path(root: Path | str | None = None) -> Path:
    return db_root(root) / HOTSPOT_DB_NAME


def cache_db_path(root: Path | str | None = None) -> Path:
    return db_root(root) / CACHE_DB_NAME


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


HOTSPOT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kv_config (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leases (
    name TEXT PRIMARY KEY,
    owner_pid INTEGER NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS hotspot_days (
    date TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'unknown',
    manifest_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hotspot_events (
    date TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    heat_percentile REAL NOT NULL DEFAULT 0.0,
    event_level TEXT NOT NULL DEFAULT 'C',
    payload_json TEXT NOT NULL,
    PRIMARY KEY (date, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_events_date_seq ON hotspot_events(date, seq);

CREATE TABLE IF NOT EXISTS hotspot_analysis (
    date TEXT NOT NULL,
    event_id TEXT NOT NULL,
    borrowable INTEGER,
    confidence TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (date, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_analysis_date ON hotspot_analysis(date);

CREATE TABLE IF NOT EXISTS hotspot_mappings (
    date TEXT NOT NULL,
    form INTEGER NOT NULL DEFAULT 2277,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (date, form, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_mappings_date_form ON hotspot_mappings(date, form, seq);

CREATE TABLE IF NOT EXISTS hotspot_insights (
    insight_id TEXT PRIMARY KEY,
    date TEXT NOT NULL DEFAULT '',
    event_id TEXT NOT NULL DEFAULT '',
    category_key TEXT NOT NULL DEFAULT '',
    form INTEGER NOT NULL DEFAULT 2277,
    status TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    html_report TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_hotspot_insights_event ON hotspot_insights(event_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS ecom_days (
    date TEXT PRIMARY KEY,
    manifest_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ecom_items (
    date TEXT NOT NULL,
    platform TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    group_name TEXT NOT NULL DEFAULT '',
    rank INTEGER NOT NULL DEFAULT 0,
    heat_percentile REAL NOT NULL DEFAULT 0.0,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (date, platform, event_id)
);
CREATE INDEX IF NOT EXISTS idx_ecom_items_date_plat ON ecom_items(date, platform, seq);

CREATE TABLE IF NOT EXISTS trend_indexes (
    form INTEGER NOT NULL,
    snapshot_date TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    built_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (form, snapshot_date)
);

CREATE TABLE IF NOT EXISTS routine_runs (
    batch_id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'pull',
    trigger TEXT NOT NULL DEFAULT 'schedule',
    status TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    elapsed_s REAL NOT NULL DEFAULT 0.0,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routine_runs_date ON routine_runs(date, started_at);

CREATE TABLE IF NOT EXISTS routine_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routine_logs_date_source ON routine_logs(date, source, id);
"""

CACHE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ecom_images (
    date TEXT NOT NULL,
    platform TEXT NOT NULL,
    image_key TEXT NOT NULL,
    content_type TEXT NOT NULL DEFAULT 'image/jpeg',
    bytes_len INTEGER NOT NULL DEFAULT 0,
    data BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (date, platform, image_key)
);
CREATE INDEX IF NOT EXISTS idx_ecom_images_date ON ecom_images(date);

CREATE TABLE IF NOT EXISTS vlm_index_meta (
    form INTEGER NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'sixdim',
    source_signature TEXT NOT NULL DEFAULT '',
    n_records INTEGER NOT NULL DEFAULT 0,
    built_at TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (form, version, kind)
);

CREATE TABLE IF NOT EXISTS vlm_index_rows (
    form INTEGER NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'sixdim',
    cid TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    PRIMARY KEY (form, version, kind, cid)
);

CREATE TABLE IF NOT EXISTS category_catalog (
    form INTEGER PRIMARY KEY,
    base_date TEXT NOT NULL DEFAULT '',
    source_sha256 TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    built_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS category_profiles (
    form INTEGER NOT NULL,
    base_date TEXT NOT NULL,
    vlm_version TEXT NOT NULL,
    category_key TEXT NOT NULL,
    available INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    built_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (form, base_date, vlm_version, category_key)
);
CREATE INDEX IF NOT EXISTS idx_category_profiles_ver ON category_profiles(form, base_date, vlm_version);

CREATE TABLE IF NOT EXISTS trend_baseline (
    form INTEGER PRIMARY KEY,
    source_signature TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    built_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS map_select_cache (
    cache_key TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0.0,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_map_select_created ON map_select_cache(created_at);
"""


def _open_configured(db_file: Path, schema_sql: str, kind: str) -> sqlite3.Connection:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conns: dict[tuple[str, str], sqlite3.Connection] = getattr(_LOCAL, "conns", None) or {}
    key = (str(db_file), kind)
    conn = conns.get(key)
    if conn is not None:
        try:
            conn.execute("SELECT 1")
            if not db_file.exists():
                conn.close()
                conns.pop(key, None)
                conn = None
        except sqlite3.Error:
            conns.pop(key, None)
            conn = None

    if conn is None:
        conn = sqlite3.connect(str(db_file), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        conns[key] = conn
        _LOCAL.conns = conns

    with _INIT_LOCK:
        if key not in _INITIALIZED or not db_file.exists():
            conn.executescript(schema_sql)
            _INITIALIZED.add(key)
    return conn


def connect_hotspot(root: Path | str | None = None) -> sqlite3.Connection:
    return _open_configured(hotspot_db_path(root), HOTSPOT_SCHEMA_SQL, "hotspot")


def connect_cache(root: Path | str | None = None) -> sqlite3.Connection:
    return _open_configured(cache_db_path(root), CACHE_SCHEMA_SQL, "cache")


def close_thread_connections() -> None:
    conns: dict[tuple[str, str], sqlite3.Connection] = getattr(_LOCAL, "conns", None) or {}
    for conn in list(conns.values()):
        try:
            conn.close()
        except sqlite3.Error:
            pass
    conns.clear()


@contextlib.contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """显式即时写事务（BEGIN IMMEDIATE），避免并发读写死锁。"""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _loads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


# --------------------------------------------------------------------- KV 与租约锁
def get_kv_row(key: str, *, root: Path | str | None = None) -> dict[str, Any] | None:
    """读一条 KV 及其写入时间，供「进度是否还在推进」这类判定使用。"""
    db_file = hotspot_db_path(root)
    if not db_file.is_file():
        return None
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT value_json, updated_at FROM kv_config WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    return {"value": _loads(row["value_json"]), "updated_at": str(row["updated_at"] or "")}


def reconcile_interrupted_progress() -> list[str]:
    """服务启动时把残留的 running 进度标成 interrupted。

    后台构建线程随进程退出而消失，``kv_config`` 里的进度却留在 ``running``，
    页面会永远停在某个百分比。这里在启动时统一收拾：凡是 ``running`` 且
    写入者不是当前进程（或旧数据没有 pid 字段）的进度，一律标记为中断。
    返回被标记的 key，供启动日志核对。
    """
    if not hotspot_db_path().is_file():
        return []
    conn = connect_hotspot()
    marks: list[tuple[str, str]] = []
    for row in conn.execute(
        "SELECT key, value_json FROM kv_config "
        "WHERE key LIKE 'vlm_progress:%' OR key LIKE 'profile_progress:%'"
    ).fetchall():
        key = str(row["key"])
        payload = _loads(row["value_json"], {}) or {}
        if not isinstance(payload, dict) or payload.get("status") != "running":
            continue
        pid = payload.get("pid")
        try:
            alive = bool(pid) and _pid_alive(int(pid)) and int(pid) == os.getpid()
        except (TypeError, ValueError):
            alive = False
        if alive:
            continue
        payload.update({
            "status": "interrupted",
            "stage": "上次构建被中断（服务重启或进程退出），请重新触发",
            "stale": True,
        })
        set_kv(key, payload)
        marks.append((key, str(payload.get("percent") or 0)))
    return [f"{k}@{p}%" for k, p in marks]


def get_kv(key: str, default: Any = None, *, root: Path | str | None = None) -> Any:
    db_file = hotspot_db_path(root)
    if not db_file.is_file():
        return default
    conn = connect_hotspot(root)
    row = conn.execute("SELECT value_json FROM kv_config WHERE key = ?", (key,)).fetchone()
    return _loads(row["value_json"], default) if row else default


def set_kv(key: str, value: Any, *, root: Path | str | None = None) -> None:
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO kv_config(key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, _dumps(value), now_iso()),
        )


def delete_kv(key: str, *, root: Path | str | None = None) -> None:
    db_file = hotspot_db_path(root)
    if not db_file.is_file():
        return
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute("DELETE FROM kv_config WHERE key = ?", (key,))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


_INPROC_LEASES: set[tuple[str, str]] = set()
_INPROC_LOCK = threading.Lock()


@contextlib.contextmanager
def acquire_lease(name: str, *, ttl_seconds: float = 1800.0,
                  root: Path | str | None = None) -> Iterator[bool]:
    """非阻塞单实例租约（同进程多线程 + 跨进程均防重入，零锁文件）。"""
    resolved = str(db_root(root))
    mem_key = (resolved, name)
    with _INPROC_LOCK:
        if mem_key in _INPROC_LEASES:
            yield False
            return
        _INPROC_LEASES.add(mem_key)

    acquired = False
    pid = os.getpid()
    now = time.time()
    conn = connect_hotspot(root)
    try:
        with tx(conn):
            row = conn.execute(
                "SELECT owner_pid, expires_at FROM leases WHERE name = ?", (name,)
            ).fetchone()
            if row is not None:
                owner = int(row["owner_pid"] or 0)
                exp = float(row["expires_at"] or 0.0)
                if exp > now and owner != pid and _pid_alive(owner):
                    acquired = False
                else:
                    conn.execute(
                        "UPDATE leases SET owner_pid=?, acquired_at=?, expires_at=? WHERE name=?",
                        (pid, now, now + ttl_seconds, name),
                    )
                    acquired = True
            else:
                conn.execute(
                    "INSERT INTO leases(name, owner_pid, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
                    (name, pid, now, now + ttl_seconds),
                )
                acquired = True
        yield acquired
    finally:
        if acquired:
            try:
                with tx(conn):
                    conn.execute("DELETE FROM leases WHERE name = ? AND owner_pid = ?", (name, pid))
            except sqlite3.Error:
                pass
        with _INPROC_LOCK:
            _INPROC_LEASES.discard(mem_key)


# --------------------------------------------------------------------- 热点快照（hotspot.db）
def norm_day(day: str | None) -> str:
    return str(day or "").replace("-", "").strip()


def list_hotspot_dates(root: Path | str | None = None) -> list[str]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT DISTINCT d FROM ("
        "  SELECT date AS d FROM hotspot_days "
        "  UNION SELECT DISTINCT date AS d FROM hotspot_events"
        ") WHERE length(d)=8 ORDER BY d ASC"
    ).fetchall()
    return [str(r["d"]) for r in rows if str(r["d"]).isdigit()]


def has_hotspot_day(day: str, *, root: Path | str | None = None) -> bool:
    if not hotspot_db_path(root).is_file():
        return False
    d = norm_day(day)
    conn = connect_hotspot(root)
    r1 = conn.execute("SELECT 1 FROM hotspot_days WHERE date = ? LIMIT 1", (d,)).fetchone()
    if r1:
        return True
    r2 = conn.execute("SELECT 1 FROM hotspot_events WHERE date = ? LIMIT 1", (d,)).fetchone()
    return bool(r2)


def get_latest_hotspot_date(root: Path | str | None = None) -> str | None:
    ptr = get_kv("hotspot:latest", {}, root=root) or {}
    d = norm_day(ptr.get("date"))
    if d and has_hotspot_day(d, root=root):
        return d
    if d:
        dates = list_hotspot_dates(root)
        return dates[-1] if dates else d
    dates = list_hotspot_dates(root)
    return dates[-1] if dates else None


def set_latest_hotspot_date(day: str, *, root: Path | str | None = None) -> None:
    set_kv("hotspot:latest", {"date": norm_day(day)}, root=root)


def get_day_manifest(day: str, *, root: Path | str | None = None) -> dict[str, Any]:
    if not hotspot_db_path(root).is_file():
        return {}
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT manifest_json FROM hotspot_days WHERE date = ?", (norm_day(day),)
    ).fetchone()
    data = _loads(row["manifest_json"], {}) if row else {}
    return data if isinstance(data, dict) else {}


def save_day_manifest(day: str, manifest: dict[str, Any], *,
                      root: Path | str | None = None) -> None:
    d = norm_day(day)
    status = str(manifest.get("status") or "pulled")
    created = str(manifest.get("created_at") or now_iso())
    updated = str(manifest.get("updated_at") or now_iso())
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO hotspot_days(date, status, manifest_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(date) DO UPDATE SET "
            "status=excluded.status, manifest_json=excluded.manifest_json, "
            "created_at=CASE WHEN hotspot_days.created_at='' THEN excluded.created_at ELSE hotspot_days.created_at END, "
            "updated_at=excluded.updated_at",
            (d, status, _dumps(manifest), created, updated),
        )


def get_events(day: str, *, root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT payload_json FROM hotspot_events WHERE date = ? ORDER BY seq ASC",
        (norm_day(day),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _loads(r["payload_json"])
        if isinstance(item, dict):
            out.append(item)
    return out


def replace_events(day: str, events: list[dict[str, Any]], *,
                   root: Path | str | None = None) -> None:
    d = norm_day(day)
    conn = connect_hotspot(root)
    records = []
    for seq, row in enumerate(events):
        eid = str(row.get("event_id") or f"seq-{seq}")
        records.append((
            d,
            eid,
            seq,
            str(row.get("title") or row.get("event") or ""),
            str(row.get("source") or ""),
            float(row.get("heat_percentile") or 0.0),
            str(row.get("event_level") or "C"),
            _dumps(row),
        ))
    with tx(conn):
        conn.execute("DELETE FROM hotspot_events WHERE date = ?", (d,))
        if records:
            conn.executemany(
                "INSERT OR REPLACE INTO hotspot_events"
                "(date, event_id, seq, title, source, heat_percentile, event_level, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                records,
            )


def get_analysis(day: str, *, root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT payload_json FROM hotspot_analysis WHERE date = ? ORDER BY rowid ASC",
        (norm_day(day),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _loads(r["payload_json"])
        if isinstance(item, dict):
            out.append(item)
    return out


def upsert_analysis(day: str, rows: list[dict[str, Any]], *,
                    replace_all: bool = False,
                    root: Path | str | None = None) -> None:
    d = norm_day(day)
    conn = connect_hotspot(root)
    ts = now_iso()
    records = []
    for idx, row in enumerate(rows):
        eid = str(row.get("event_id") or f"anon-{idx}")
        b = row.get("borrowable")
        b_int = 1 if b is True else (0 if b is False else None)
        records.append((
            d,
            eid,
            b_int,
            str(row.get("confidence") or ""),
            _dumps(row),
            str(row.get("judged_at") or ts),
        ))
    with tx(conn):
        if replace_all:
            conn.execute("DELETE FROM hotspot_analysis WHERE date = ?", (d,))
        if records:
            conn.executemany(
                "INSERT INTO hotspot_analysis"
                "(date, event_id, borrowable, confidence, payload_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(date, event_id) DO UPDATE SET "
                "borrowable=excluded.borrowable, confidence=excluded.confidence, "
                "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                records,
            )


def prune_orphan_analysis(day: str, valid_event_ids: set[str], *,
                          root: Path | str | None = None) -> None:
    if not hotspot_db_path(root).is_file():
        return
    d = norm_day(day)
    existing = get_analysis(d, root=root)
    if not existing:
        return
    kept = [r for r in existing if str(r.get("event_id")) in valid_event_ids]
    if len(kept) != len(existing):
        upsert_analysis(d, kept, replace_all=True, root=root)


def get_judge_progress(day: str, *, root: Path | str | None = None) -> dict[str, Any]:
    data = get_kv(f"judge_progress:{norm_day(day)}", {}, root=root)
    return data if isinstance(data, dict) else {}


def set_judge_progress(day: str, payload: dict[str, Any], *,
                       root: Path | str | None = None) -> None:
    set_kv(f"judge_progress:{norm_day(day)}", payload, root=root)


# --------------------------------------------------------------------- 类目映射（hotspot.db）
def get_mappings(day: str, form: int = 2277, *,
                 root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT payload_json FROM hotspot_mappings WHERE date = ? AND form = ? ORDER BY seq ASC",
        (norm_day(day), int(form)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _loads(r["payload_json"])
        if isinstance(item, dict):
            out.append(item)
    return out


def save_mappings(day: str, rows: list[dict[str, Any]], form: int = 2277, *,
                  replace_all: bool = True,
                  root: Path | str | None = None) -> None:
    d = norm_day(day)
    f = int(form)
    ts = now_iso()
    conn = connect_hotspot(root)
    records = []
    for seq, row in enumerate(rows):
        eid = str(row.get("event_id") or f"seq-{seq}")
        records.append((
            d, f, eid, seq,
            str(row.get("status") or row.get("map_status") or ""),
            _dumps(row),
            ts,
        ))
    with tx(conn):
        if replace_all:
            conn.execute("DELETE FROM hotspot_mappings WHERE date = ? AND form = ?", (d, f))
        if records:
            conn.executemany(
                "INSERT INTO hotspot_mappings(date, form, event_id, seq, status, payload_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(date, form, event_id) DO UPDATE SET "
                "seq=excluded.seq, status=excluded.status, payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                records,
            )


def get_map_manifest(day: str, form: int = 2277, *,
                     root: Path | str | None = None) -> dict[str, Any]:
    data = get_kv(f"map_manifest:{norm_day(day)}:{int(form)}", {}, root=root)
    return data if isinstance(data, dict) else {}


def set_map_manifest(day: str, manifest: dict[str, Any], form: int = 2277, *,
                     root: Path | str | None = None) -> None:
    set_kv(f"map_manifest:{norm_day(day)}:{int(form)}", manifest, root=root)


def get_map_error(day: str, *, root: Path | str | None = None) -> str:
    data = get_kv(f"map_error:{norm_day(day)}", "", root=root)
    return str(data or "")


def set_map_error(day: str, error: str, *, root: Path | str | None = None) -> None:
    if error:
        set_kv(f"map_error:{norm_day(day)}", str(error)[:1000], root=root)
    else:
        delete_kv(f"map_error:{norm_day(day)}", root=root)


# --------------------------------------------------------------------- 爆点解析（hotspot.db）
def save_insight(insight_id: str, record: dict[str, Any], *,
                 html_report: str | None = None,
                 root: Path | str | None = None) -> None:
    conn = connect_hotspot(root)
    ts = str(record.get("generated_at") or now_iso())
    day = norm_day(str(record.get("date") or ""))
    eid = str(record.get("event_id") or "")
    cat = str(record.get("category_key") or "")
    form = int(record.get("template_id") or 2277)
    status = str(record.get("status") or "")
    with tx(conn):
        if html_report is None:
            prev = conn.execute(
                "SELECT html_report FROM hotspot_insights WHERE insight_id = ?", (insight_id,)
            ).fetchone()
            report = str(prev["html_report"] or "") if prev else ""
        else:
            report = html_report
        conn.execute(
            "INSERT INTO hotspot_insights"
            "(insight_id, date, event_id, category_key, form, status, payload_json, html_report, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(insight_id) DO UPDATE SET "
            "date=excluded.date, event_id=excluded.event_id, category_key=excluded.category_key, "
            "form=excluded.form, status=excluded.status, payload_json=excluded.payload_json, "
            "html_report=excluded.html_report, updated_at=excluded.updated_at",
            (insight_id, day, eid, cat, form, status, _dumps(record), report, ts),
        )


def save_insight_report(insight_id: str, html_report: str, *,
                        root: Path | str | None = None) -> None:
    conn = connect_hotspot(root)
    with tx(conn):
        cur = conn.execute(
            "UPDATE hotspot_insights SET html_report = ?, updated_at = ? WHERE insight_id = ?",
            (html_report, now_iso(), insight_id),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO hotspot_insights"
                "(insight_id, date, event_id, category_key, form, status, payload_json, html_report, updated_at) "
                "VALUES (?, '', '', '', 2277, 'report_only', '{}', ?, ?)",
                (insight_id, html_report, now_iso()),
            )


def get_insight(insight_id: str, *, root: Path | str | None = None) -> dict[str, Any] | None:
    if not hotspot_db_path(root).is_file():
        return None
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT payload_json FROM hotspot_insights WHERE insight_id = ?", (insight_id,)
    ).fetchone()
    if not row:
        return None
    data = _loads(row["payload_json"])
    return data if isinstance(data, dict) and data else None


def get_insight_report(insight_id: str, *, root: Path | str | None = None) -> str | None:
    if not hotspot_db_path(root).is_file():
        return None
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT html_report FROM hotspot_insights WHERE insight_id = ?", (insight_id,)
    ).fetchone()
    if not row or not row["html_report"]:
        return None
    return str(row["html_report"])


def list_insights(root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT insight_id, payload_json, updated_at FROM hotspot_insights "
        "WHERE payload_json != '{}' ORDER BY updated_at DESC, rowid DESC"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        row = _loads(r["payload_json"], {})
        if not isinstance(row, dict) or not row:
            continue
        out.append({
            "insight_id": str(r["insight_id"]),
            "event_id": row.get("event_id"),
            "title": (row.get("event") or {}).get("title"),
            "category_key": row.get("category_key"),
            "category_raw": (row.get("mapping") or {}).get("category_raw"),
            "status": row.get("status"),
            "brief_count": row.get("brief_count"),
            "n_facts": len(row.get("facts") or []),
            "generated_at": row.get("generated_at") or r["updated_at"],
        })
    return out


def find_insight_by_event(event_id: str, category_key: str = "", *,
                          root: Path | str | None = None) -> tuple[str, dict[str, Any]] | None:
    if not hotspot_db_path(root).is_file():
        return None
    conn = connect_hotspot(root)
    if category_key:
        row = conn.execute(
            "SELECT insight_id, payload_json FROM hotspot_insights "
            "WHERE event_id = ? AND category_key = ? AND payload_json != '{}' "
            "ORDER BY updated_at DESC LIMIT 1",
            (event_id, category_key),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT insight_id, payload_json FROM hotspot_insights "
            "WHERE event_id = ? AND payload_json != '{}' "
            "ORDER BY updated_at DESC LIMIT 1",
            (event_id,),
        ).fetchone()
    if not row:
        return None
    payload = _loads(row["payload_json"])
    if not isinstance(payload, dict) or not payload:
        return None
    return str(row["insight_id"]), payload


# --------------------------------------------------------------------- 爆款图片（hotspot.db + cache.db）
def list_ecom_dates(limit: int = 14, *, root: Path | str | None = None) -> list[str]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT DISTINCT d FROM ("
        "  SELECT date AS d FROM ecom_days "
        "  UNION SELECT DISTINCT date AS d FROM ecom_items"
        ") WHERE length(d)=8 ORDER BY d DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [str(r["d"]) for r in rows if str(r["d"]).isdigit()]


def get_ecom_manifest(day: str, *, root: Path | str | None = None) -> dict[str, Any]:
    if not hotspot_db_path(root).is_file():
        return {}
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT manifest_json FROM ecom_days WHERE date = ?", (norm_day(day),)
    ).fetchone()
    data = _loads(row["manifest_json"], {}) if row else {}
    return data if isinstance(data, dict) else {}


def save_ecom_manifest(day: str, manifest: dict[str, Any], *,
                       root: Path | str | None = None) -> None:
    d = norm_day(day)
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO ecom_days(date, manifest_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(date) DO UPDATE SET manifest_json=excluded.manifest_json, updated_at=excluded.updated_at",
            (d, _dumps(manifest), now_iso()),
        )


def replace_ecom_items(day: str, platform: str, events: list[dict[str, Any]], *,
                       root: Path | str | None = None) -> None:
    d = norm_day(day)
    p = str(platform)
    conn = connect_hotspot(root)
    records = []
    for seq, ev in enumerate(events):
        records.append((
            d,
            p,
            str(ev.get("event_id") or f"seq-{seq}"),
            seq,
            str(ev.get("group") or ""),
            int(ev.get("rank") or seq + 1),
            float(ev.get("heat_percentile") or 0.0),
            _dumps(ev),
        ))
    with tx(conn):
        conn.execute("DELETE FROM ecom_items WHERE date = ? AND platform = ?", (d, p))
        if records:
            conn.executemany(
                "INSERT INTO ecom_items"
                "(date, platform, event_id, seq, group_name, rank, heat_percentile, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                records,
            )


def get_ecom_items(day: str, platform: str | None = None, *,
                   root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    d = norm_day(day)
    conn = connect_hotspot(root)
    if platform:
        rows = conn.execute(
            "SELECT platform, payload_json FROM ecom_items WHERE date = ? AND platform = ? ORDER BY seq ASC",
            (d, str(platform)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT platform, payload_json FROM ecom_items WHERE date = ? ORDER BY platform ASC, seq ASC",
            (d,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _loads(r["payload_json"])
        if isinstance(item, dict):
            item.setdefault("platform", r["platform"])
            item.setdefault("source_platform", r["platform"])
            out.append(item)
    return out


def has_ecom_platform_items(day: str, platform: str, *,
                            root: Path | str | None = None) -> bool:
    if not hotspot_db_path(root).is_file():
        return False
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT 1 FROM ecom_items WHERE date = ? AND platform = ? LIMIT 1",
        (norm_day(day), str(platform)),
    ).fetchone()
    return bool(row)


def get_ecom_progress(day: str, *, root: Path | str | None = None) -> dict[str, Any]:
    data = get_kv(f"ecom_progress:{norm_day(day)}", {}, root=root)
    return data if isinstance(data, dict) else {}


def set_ecom_progress(day: str, payload: dict[str, Any], *,
                      root: Path | str | None = None) -> None:
    set_kv(f"ecom_progress:{norm_day(day)}", payload, root=root)


def save_ecom_images_batch(day: str, platform: str,
                           images: list[tuple[str, str, bytes]], *,
                           root: Path | str | None = None) -> None:
    """批量保存商品图二进制：``images`` 为 ``[(image_key, content_type, data), ...]``。"""
    if not images:
        return
    d = norm_day(day)
    p = str(platform)
    ts = now_iso()
    conn = connect_cache(root)
    records = [
        (d, p, str(img_key), str(ctype or "image/jpeg"), len(blob), sqlite3.Binary(blob), ts)
        for img_key, ctype, blob in images
        if img_key and blob
    ]
    if not records:
        return
    with tx(conn):
        conn.executemany(
            "INSERT INTO ecom_images(date, platform, image_key, content_type, bytes_len, data, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(date, platform, image_key) DO UPDATE SET "
            "content_type=excluded.content_type, bytes_len=excluded.bytes_len, "
            "data=excluded.data, created_at=excluded.created_at",
            records,
        )


def normalize_image_key(rel: str) -> str:
    raw = str(rel or "").strip().replace("\\", "/")
    return os.path.basename(raw)


def get_ecom_image(day: str, platform: str, rel: str, *,
                   root: Path | str | None = None) -> tuple[bytes, str] | None:
    if not cache_db_path(root).is_file():
        return None
    img_key = normalize_image_key(rel)
    if not img_key:
        return None
    d = norm_day(day)
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT data, content_type FROM ecom_images WHERE date = ? AND platform = ? AND image_key = ?",
        (d, str(platform), img_key),
    ).fetchone()
    if row is None and d:
        row = conn.execute(
            "SELECT data, content_type FROM ecom_images WHERE date = ? AND image_key = ? LIMIT 1",
            (d, img_key),
        ).fetchone()
    if row is None and not d:
        row = conn.execute(
            "SELECT data, content_type FROM ecom_images WHERE platform = ? AND image_key = ? ORDER BY date DESC LIMIT 1",
            (str(platform), img_key),
        ).fetchone()
    if row is None:
        return None
    return bytes(row["data"]), str(row["content_type"] or "image/jpeg")


# --------------------------------------------------------------------- 趋势索引与基准（hotspot.db + cache.db）
def save_trend_index(form: int, snapshot_date: str, payload: dict[str, Any], *,
                     root: Path | str | None = None) -> int:
    conn = connect_hotspot(root)
    raw = _dumps(payload)
    built_at = str(payload.get("built_at") or now_iso())
    schema_ver = str(payload.get("schema_version") or "")
    with tx(conn):
        conn.execute(
            "INSERT INTO trend_indexes(form, snapshot_date, schema_version, payload_json, built_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(form, snapshot_date) DO UPDATE SET "
            "schema_version=excluded.schema_version, payload_json=excluded.payload_json, built_at=excluded.built_at",
            (int(form), norm_day(snapshot_date), schema_ver, raw, built_at),
        )
    return len(raw.encode("utf-8"))


def get_trend_index(form: int, snapshot_date: str = "", *,
                    root: Path | str | None = None) -> tuple[dict[str, Any] | None, str]:
    """返回 ``(payload, built_at_or_key)``；``snapshot_date`` 为空取最新日期。"""
    if not hotspot_db_path(root).is_file():
        return None, ""
    conn = connect_hotspot(root)
    if snapshot_date:
        row = conn.execute(
            "SELECT snapshot_date, payload_json, built_at FROM trend_indexes WHERE form = ? AND snapshot_date = ?",
            (int(form), norm_day(snapshot_date)),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT snapshot_date, payload_json, built_at FROM trend_indexes WHERE form = ? ORDER BY snapshot_date DESC LIMIT 1",
            (int(form),),
        ).fetchone()
    if not row:
        return None, ""
    data = _loads(row["payload_json"])
    if not isinstance(data, dict):
        return None, ""
    return data, f"{row['snapshot_date']}|{row['built_at']}"


def get_trend_index_meta(form: int, *, root: Path | str | None = None) -> tuple[str, str] | None:
    """轻量读取最新趋势索引的 ``(snapshot_date, built_at)``，供内存缓存比对而不解码数 MB JSON。"""
    if not hotspot_db_path(root).is_file():
        return None
    conn = connect_hotspot(root)
    row = conn.execute(
        "SELECT snapshot_date, built_at FROM trend_indexes WHERE form = ? ORDER BY snapshot_date DESC LIMIT 1",
        (int(form),),
    ).fetchone()
    if not row:
        return None
    return str(row["snapshot_date"]), str(row["built_at"])


def list_trend_dates(form: int, *, root: Path | str | None = None) -> list[str]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT snapshot_date FROM trend_indexes WHERE form = ? ORDER BY snapshot_date ASC",
        (int(form),),
    ).fetchall()
    return [str(r["snapshot_date"]) for r in rows]


def get_trend_baseline(form: int, *, root: Path | str | None = None) -> dict[str, Any]:
    if not cache_db_path(root).is_file():
        return {}
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT payload_json FROM trend_baseline WHERE form = ?", (int(form),)
    ).fetchone()
    data = _loads(row["payload_json"], {}) if row else {}
    return data if isinstance(data, dict) else {}


def save_trend_baseline(form: int, signature: str, payload: dict[str, Any], *,
                        root: Path | str | None = None) -> None:
    conn = connect_cache(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO trend_baseline(form, source_signature, payload_json, built_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(form) DO UPDATE SET "
            "source_signature=excluded.source_signature, payload_json=excluded.payload_json, built_at=excluded.built_at",
            (int(form), str(signature), _dumps(payload), now_iso()),
        )


# --------------------------------------------------------------------- 例行台账与日志（hotspot.db）
def append_routine_run(day: str, row: dict[str, Any], *,
                       max_runs_per_day: int = 48,
                       root: Path | str | None = None) -> None:
    d = norm_day(day)
    batch_id = str(row.get("batch_id") or f"run-{d}-{int(time.time() * 1000)}")
    kind = str(row.get("kind") or "pull")
    trigger = str(row.get("trigger") or "schedule")
    status = str(row.get("status") or "")
    started = str(row.get("started_at") or now_iso())
    finished = str(row.get("finished_at") or "")
    elapsed = float(row.get("elapsed_s") or 0.0)
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO routine_runs"
            "(batch_id, date, kind, trigger, status, started_at, finished_at, elapsed_s, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(batch_id) DO UPDATE SET "
            "status=excluded.status, finished_at=excluded.finished_at, "
            "elapsed_s=excluded.elapsed_s, payload_json=excluded.payload_json",
            (batch_id, d, kind, trigger, status, started, finished, elapsed, _dumps(row)),
        )
        conn.execute(
            "DELETE FROM routine_runs WHERE date = ? AND batch_id NOT IN ("
            "  SELECT batch_id FROM routine_runs WHERE date = ? ORDER BY started_at DESC, rowid DESC LIMIT ?"
            ")",
            (d, d, int(max_runs_per_day)),
        )


def list_routine_runs(day: str, *, root: Path | str | None = None) -> list[dict[str, Any]]:
    if not hotspot_db_path(root).is_file():
        return []
    conn = connect_hotspot(root)
    rows = conn.execute(
        "SELECT payload_json FROM routine_runs WHERE date = ? ORDER BY started_at ASC, rowid ASC",
        (norm_day(day),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _loads(r["payload_json"])
        if isinstance(item, dict):
            out.append(item)
    return out


def append_log(day: str, source: str, content: str, *,
               root: Path | str | None = None) -> None:
    text = str(content or "")
    if not text.strip():
        return
    d = norm_day(day)
    conn = connect_hotspot(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO routine_logs(date, source, created_at, content) VALUES (?, ?, ?, ?)",
            (d, str(source), now_iso(), text),
        )


def get_logs(day: str, *, source: str = "", tail_lines: int = 200,
             root: Path | str | None = None) -> dict[str, list[str]]:
    if not hotspot_db_path(root).is_file():
        return {}
    d = norm_day(day)
    conn = connect_hotspot(root)
    if source:
        rows = conn.execute(
            "SELECT source, content FROM routine_logs WHERE date = ? AND source = ? ORDER BY id DESC LIMIT 60",
            (d, source),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT source, content FROM routine_logs WHERE date = ? ORDER BY id DESC LIMIT 180",
            (d,),
        ).fetchall()
    by_source: dict[str, list[str]] = {}
    for r in reversed(rows):
        src = str(r["source"])
        by_source.setdefault(src, []).extend(str(r["content"] or "").splitlines())
    return {src: lines[-tail_lines:] for src, lines in by_source.items() if lines}


# --------------------------------------------------------------------- VLM / 目录 / 画像 / 映射缓存（cache.db）
def get_vlm_meta(form: int, version: str, kind: str = "sixdim", *,
                 root: Path | str | None = None) -> dict[str, Any] | None:
    if not cache_db_path(root).is_file():
        return None
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT source_signature, n_records, built_at, meta_json FROM vlm_index_meta "
        "WHERE form = ? AND version = ? AND kind = ?",
        (int(form), str(version), str(kind)),
    ).fetchone()
    if not row:
        return None
    meta = _loads(row["meta_json"], {})
    if not isinstance(meta, dict):
        meta = {}
    meta.update({
        "source_signature": str(row["source_signature"]),
        "n_records": int(row["n_records"]),
        "built_at": str(row["built_at"]),
    })
    return meta


def load_vlm_rows(form: int, version: str, kind: str = "sixdim", *,
                  root: Path | str | None = None) -> dict[str, dict[str, list[str]]]:
    if not cache_db_path(root).is_file():
        return {}
    conn = connect_cache(root)
    rows = conn.execute(
        "SELECT cid, tags_json FROM vlm_index_rows WHERE form = ? AND version = ? AND kind = ?",
        (int(form), str(version), str(kind)),
    ).fetchall()
    out: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        tags = _loads(r["tags_json"])
        if isinstance(tags, dict):
            out[str(r["cid"])] = tags
    return out


def load_vlm_cids(form: int, version: str, kind: str = "sixdim", *,
                  root: Path | str | None = None) -> set[str]:
    if not cache_db_path(root).is_file():
        return set()
    conn = connect_cache(root)
    rows = conn.execute(
        "SELECT cid FROM vlm_index_rows WHERE form = ? AND version = ? AND kind = ?",
        (int(form), str(version), str(kind)),
    ).fetchall()
    return {str(r["cid"]) for r in rows}


def save_vlm_index(form: int, version: str, kind: str,
                   signature: str, new_rows: dict[str, dict[str, list[str]]],
                   meta: dict[str, Any], *,
                   replace_all: bool = False,
                   root: Path | str | None = None) -> tuple[int, int]:
    """保存 VLM 紧凑索引；返回 ``(total_records, approx_bytes)``。"""
    f = int(form)
    v = str(version)
    k = str(kind)
    conn = connect_cache(root)
    records = [(f, v, k, str(cid), _dumps(tags)) for cid, tags in new_rows.items() if cid and tags]
    with tx(conn):
        if replace_all:
            conn.execute(
                "DELETE FROM vlm_index_rows WHERE form = ? AND version = ? AND kind = ?",
                (f, v, k),
            )
        if records:
            conn.executemany(
                "INSERT OR REPLACE INTO vlm_index_rows(form, version, kind, cid, tags_json) "
                "VALUES (?, ?, ?, ?, ?)",
                records,
            )
        stat = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(cid) + LENGTH(tags_json)), 0) AS sz "
            "FROM vlm_index_rows WHERE form = ? AND version = ? AND kind = ?",
            (f, v, k),
        ).fetchone()
        total = int(stat["cnt"] or 0) if stat else 0
        approx_bytes = int(stat["sz"] or 0) if stat else 0
        built_at = str(meta.get("built_at") or now_iso())
        full_meta = {**meta, "n_records": total, "bytes": approx_bytes, "built_at": built_at}
        conn.execute(
            "INSERT INTO vlm_index_meta(form, version, kind, source_signature, n_records, built_at, meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(form, version, kind) DO UPDATE SET "
            "source_signature=excluded.source_signature, n_records=excluded.n_records, "
            "built_at=excluded.built_at, meta_json=excluded.meta_json",
            (f, v, k, str(signature), total, built_at, _dumps(full_meta)),
        )
    return total, approx_bytes


def get_catalog(form: int, *, root: Path | str | None = None) -> tuple[dict[str, Any] | None, str, int]:
    """返回 ``(payload, built_at, bytes_len)``。"""
    if not cache_db_path(root).is_file():
        return None, "", 0
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT payload_json, built_at FROM category_catalog WHERE form = ?", (int(form),)
    ).fetchone()
    if not row:
        return None, "", 0
    raw = str(row["payload_json"] or "")
    data = _loads(raw)
    if not isinstance(data, dict):
        return None, "", 0
    return data, str(row["built_at"] or ""), len(raw.encode("utf-8"))


def save_catalog(form: int, payload: dict[str, Any], *,
                 root: Path | str | None = None) -> int:
    conn = connect_cache(root)
    raw = _dumps(payload)
    built_at = now_iso()
    base_date = str(payload.get("base_date") or "")
    sha = str(payload.get("source_sha256") or "")
    with tx(conn):
        conn.execute(
            "INSERT INTO category_catalog(form, base_date, source_sha256, payload_json, built_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(form) DO UPDATE SET "
            "base_date=excluded.base_date, source_sha256=excluded.source_sha256, "
            "payload_json=excluded.payload_json, built_at=excluded.built_at",
            (int(form), base_date, sha, raw, built_at),
        )
    return len(raw.encode("utf-8"))


def get_category_profile(form: int, base_date: str, vlm_version: str, category_key: str, *,
                         root: Path | str | None = None) -> dict[str, Any] | None:
    if not cache_db_path(root).is_file():
        return None
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT payload_json FROM category_profiles "
        "WHERE form = ? AND base_date = ? AND vlm_version = ? AND category_key = ?",
        (int(form), str(base_date), str(vlm_version), str(category_key)),
    ).fetchone()
    if not row:
        return None
    data = _loads(row["payload_json"])
    return data if isinstance(data, dict) else None


def save_category_profile(form: int, base_date: str, vlm_version: str,
                          category_key: str, profile: dict[str, Any], *,
                          root: Path | str | None = None) -> None:
    conn = connect_cache(root)
    avail = 1 if profile.get("available") else 0
    with tx(conn):
        conn.execute(
            "INSERT INTO category_profiles(form, base_date, vlm_version, category_key, available, payload_json, built_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(form, base_date, vlm_version, category_key) DO UPDATE SET "
            "available=excluded.available, payload_json=excluded.payload_json, built_at=excluded.built_at",
            (int(form), str(base_date), str(vlm_version), str(category_key), avail, _dumps(profile), now_iso()),
        )


def save_category_profiles_batch(form: int, base_date: str, vlm_version: str,
                                 profiles: list[tuple[str, dict[str, Any]]], *,
                                 root: Path | str | None = None) -> None:
    if not profiles:
        return
    conn = connect_cache(root)
    ts = now_iso()
    records = [
        (int(form), str(base_date), str(vlm_version), str(ck), 1 if p.get("available") else 0, _dumps(p), ts)
        for ck, p in profiles
    ]
    with tx(conn):
        conn.executemany(
            "INSERT INTO category_profiles(form, base_date, vlm_version, category_key, available, payload_json, built_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(form, base_date, vlm_version, category_key) DO UPDATE SET "
            "available=excluded.available, payload_json=excluded.payload_json, built_at=excluded.built_at",
            records,
        )


def list_cached_profile_keys(form: int, base_date: str, vlm_version: str, *,
                             root: Path | str | None = None) -> set[str]:
    if not cache_db_path(root).is_file():
        return set()
    conn = connect_cache(root)
    rows = conn.execute(
        "SELECT category_key FROM category_profiles WHERE form = ? AND base_date = ? AND vlm_version = ?",
        (int(form), str(base_date), str(vlm_version)),
    ).fetchall()
    return {str(r["category_key"]) for r in rows}


def get_profile_stats(form: int, base_date: str, vlm_version: str, *,
                      root: Path | str | None = None) -> tuple[int, int]:
    """返回 ``(n_profiles, approx_bytes)``。"""
    if not cache_db_path(root).is_file():
        return 0, 0
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(payload_json)), 0) AS sz "
        "FROM category_profiles WHERE form = ? AND base_date = ? AND vlm_version = ?",
        (int(form), str(base_date), str(vlm_version)),
    ).fetchone()
    if not row:
        return 0, 0
    return int(row["cnt"] or 0), int(row["sz"] or 0)


def get_map_select_cache(cache_key: str, *,
                         root: Path | str | None = None) -> dict[str, Any] | None:
    if not cache_db_path(root).is_file():
        return None
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT schema_version, model, created_at, result_json FROM map_select_cache WHERE cache_key = ?",
        (str(cache_key),),
    ).fetchone()
    if not row:
        return None
    res = _loads(row["result_json"])
    if not isinstance(res, dict):
        return None
    return {
        "schema": str(row["schema_version"]),
        "model": str(row["model"]),
        "created_at": float(row["created_at"]),
        "result": res,
    }


def save_map_select_cache(cache_key: str, schema_version: str, model: str,
                          created_at: float, result: dict[str, Any], *,
                          root: Path | str | None = None) -> None:
    conn = connect_cache(root)
    with tx(conn):
        conn.execute(
            "INSERT INTO map_select_cache(cache_key, schema_version, model, created_at, result_json) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "schema_version=excluded.schema_version, model=excluded.model, "
            "created_at=excluded.created_at, result_json=excluded.result_json",
            (str(cache_key), str(schema_version), str(model), float(created_at), _dumps(result)),
        )


def map_select_cache_stats(*, root: Path | str | None = None) -> tuple[int, int]:
    if not cache_db_path(root).is_file():
        return 0, 0
    conn = connect_cache(root)
    row = conn.execute(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(result_json)), 0) AS sz FROM map_select_cache"
    ).fetchone()
    if not row:
        return 0, 0
    return int(row["cnt"] or 0), int(row["sz"] or 0)


# --------------------------------------------------------------------- 数据库体检与维护
def db_file_total_size(db_file: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_file) + suffix)
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def storage_overview(root: Path | str | None = None) -> dict[str, Any]:
    """汇总双 SQLite 数据库的磁盘体积与各表行数/逻辑字节数。"""
    resolved = db_root(root)
    h_path = hotspot_db_path(resolved)
    c_path = cache_db_path(resolved)
    h_size = db_file_total_size(h_path)
    c_size = db_file_total_size(c_path)

    h_tables: dict[str, dict[str, int]] = {}
    if h_path.is_file():
        conn = connect_hotspot(resolved)
        for tbl, expr in (
            ("kv_config", "LENGTH(value_json)"),
            ("hotspot_days", "LENGTH(manifest_json)"),
            ("hotspot_events", "LENGTH(payload_json)"),
            ("hotspot_analysis", "LENGTH(payload_json)"),
            ("hotspot_mappings", "LENGTH(payload_json)"),
            ("hotspot_insights", "LENGTH(payload_json) + LENGTH(html_report)"),
            ("ecom_days", "LENGTH(manifest_json)"),
            ("ecom_items", "LENGTH(payload_json)"),
            ("trend_indexes", "LENGTH(payload_json)"),
            ("routine_runs", "LENGTH(payload_json)"),
            ("routine_logs", "LENGTH(content)"),
        ):
            r = conn.execute(
                f"SELECT COUNT(*) AS cnt, COALESCE(SUM({expr}), 0) AS sz FROM {tbl}"
            ).fetchone()
            h_tables[tbl] = {"rows": int(r["cnt"] or 0), "bytes": int(r["sz"] or 0)}

    c_tables: dict[str, dict[str, int]] = {}
    if c_path.is_file():
        conn = connect_cache(resolved)
        # 大表避免全表扫描 BLOB / 大文本列：ecom_images 只汇总整数列 bytes_len，
        # vlm_index_rows 直接从 vlm_index_meta 读取已记录的 n_records 与 bytes。
        r_img = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(bytes_len), 0) AS sz FROM ecom_images"
        ).fetchone()
        c_tables["ecom_images"] = {"rows": int(r_img["cnt"] or 0), "bytes": int(r_img["sz"] or 0)}

        meta_rows = conn.execute("SELECT n_records, meta_json FROM vlm_index_meta").fetchall()
        vlm_rows_cnt = 0
        vlm_rows_bytes = 0
        meta_bytes = 0
        for mr in meta_rows:
            vlm_rows_cnt += int(mr["n_records"] or 0)
            raw_m = str(mr["meta_json"] or "")
            meta_bytes += len(raw_m.encode("utf-8"))
            parsed_m = _loads(raw_m, {}) or {}
            vlm_rows_bytes += int(parsed_m.get("bytes") or 0)
        c_tables["vlm_index_meta"] = {"rows": len(meta_rows), "bytes": meta_bytes}
        c_tables["vlm_index_rows"] = {"rows": vlm_rows_cnt, "bytes": vlm_rows_bytes}

        for tbl, expr in (
            ("category_catalog", "LENGTH(payload_json)"),
            ("category_profiles", "LENGTH(payload_json)"),
            ("trend_baseline", "LENGTH(payload_json)"),
            ("map_select_cache", "LENGTH(result_json)"),
        ):
            r = conn.execute(
                f"SELECT COUNT(*) AS cnt, COALESCE(SUM({expr}), 0) AS sz FROM {tbl}"
            ).fetchone()
            c_tables[tbl] = {"rows": int(r["cnt"] or 0), "bytes": int(r["sz"] or 0)}

    return {
        "root": str(resolved),
        "hotspot_db": {
            "path": str(h_path),
            "exists": h_path.is_file(),
            "bytes": h_size,
            "tables": h_tables,
        },
        "cache_db": {
            "path": str(c_path),
            "exists": c_path.is_file(),
            "bytes": c_size,
            "tables": c_tables,
        },
        "total_bytes": h_size + c_size,
    }


def checkpoint_and_vacuum(root: Path | str | None = None, *,
                          vacuum_hotspot: bool = True,
                          vacuum_cache: bool = True) -> None:
    resolved = db_root(root)
    if vacuum_hotspot and hotspot_db_path(resolved).is_file():
        conn = connect_hotspot(resolved)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
        except sqlite3.Error:
            pass
    if vacuum_cache and cache_db_path(resolved).is_file():
        conn = connect_cache(resolved)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
        except sqlite3.Error:
            pass


# --------------------------------------------------------------------- 历史零散文件平滑迁移
def _guess_content_type(name: str, raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n") or name.lower().endswith(".png"):
        return "image/png"
    if (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP") or name.lower().endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _read_legacy_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return default


def _read_legacy_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows


def migrate_legacy_files(root: Path | str | None = None, *,
                         remove_legacy: bool = False) -> dict[str, Any]:
    """把 ``platform_root`` 下已有零散 JSON / JSONL / 日志 / 图片平滑导入双 SQLite 库（幂等）。"""
    resolved = resolve_root(root)
    summary: dict[str, Any] = {
        "root": str(resolved),
        "hotspot_days": 0,
        "hotspot_events": 0,
        "hotspot_mappings": 0,
        "insights": 0,
        "ecom_days": 0,
        "ecom_images": 0,
        "trend_indexes": 0,
        "catalogs": 0,
        "vlm_indexes": 0,
        "profiles": 0,
        "map_cache": 0,
        "removed_paths": [],
    }
    if not resolved.is_dir():
        return summary

    # 1) 全局配置与去重键
    sched_file = resolved / "hotspot_schedule.json"
    if sched_file.is_file():
        cfg = _read_legacy_json(sched_file, {})
        if isinstance(cfg, dict) and cfg:
            set_kv("schedule", cfg, root=resolved)

    ticks_file = resolved / "hotspot_daily" / "scheduler_ticks.json"
    if ticks_file.is_file():
        ticks = _read_legacy_json(ticks_file, {})
        if isinstance(ticks, dict) and ticks:
            set_kv("scheduler_ticks", ticks, root=resolved)

    latest_file = resolved / "hotspot_daily" / "latest.json"
    if latest_file.is_file():
        ptr = _read_legacy_json(latest_file, {})
        if isinstance(ptr, dict) and ptr.get("date"):
            set_latest_hotspot_date(str(ptr["date"]), root=resolved)

    # 2) hotspot_daily/<day>
    daily_base = resolved / "hotspot_daily"
    if daily_base.is_dir():
        for day_dir in sorted(p for p in daily_base.iterdir() if p.is_dir() and p.name.isdigit()):
            day = day_dir.name
            manifest = _read_legacy_json(day_dir / "manifest.json", {})
            if isinstance(manifest, dict) and manifest:
                save_day_manifest(day, manifest, root=resolved)
            events = _read_legacy_jsonl(day_dir / "events.jsonl")
            if events:
                replace_events(day, events, root=resolved)
                summary["hotspot_events"] += len(events)
            analysis = _read_legacy_jsonl(day_dir / "analysis.jsonl")
            if analysis:
                upsert_analysis(day, analysis, replace_all=True, root=resolved)
            mappings = _read_legacy_jsonl(day_dir / "category_map.jsonl")
            if mappings:
                form = int((mappings[0].get("template_id") if mappings else 2277) or 2277)
                save_mappings(day, mappings, form=form, replace_all=True, root=resolved)
                summary["hotspot_mappings"] += len(mappings)
            map_manifest = _read_legacy_json(day_dir / "category_map_manifest.json", {})
            if isinstance(map_manifest, dict) and map_manifest:
                form = int(map_manifest.get("template_id") or 2277)
                set_map_manifest(day, map_manifest, form=form, root=resolved)
            jprog = _read_legacy_json(day_dir / "judge_progress.json", {})
            if isinstance(jprog, dict) and jprog:
                set_judge_progress(day, jprog, root=resolved)
            ledger = _read_legacy_json(day_dir / "hourly_ledger.json", {})
            if isinstance(ledger, dict):
                for run in ledger.get("runs") or []:
                    if isinstance(run, dict):
                        append_routine_run(day, run, root=resolved)
            for src_name, log_name in (("pull", "pull.log"), ("judge", "judge.log"), ("map", "map.log")):
                lp = day_dir / log_name
                if lp.is_file():
                    existing_logs = get_logs(day, source=src_name, root=resolved)
                    if not existing_logs.get(src_name):
                        try:
                            text = lp.read_text(encoding="utf-8", errors="replace")[-256_000:]
                            append_log(day, src_name, text, root=resolved)
                        except OSError:
                            pass
            summary["hotspot_days"] += 1

    # 3) insight/*.json + insight/reports/*.html
    insight_dir = resolved / "insight"
    if insight_dir.is_dir():
        reports_dir = insight_dir / "reports"
        for ipath in sorted(insight_dir.glob("*.json")):
            rec = _read_legacy_json(ipath, None)
            if not isinstance(rec, dict) or not rec:
                continue
            iid = ipath.stem
            html_path = reports_dir / f"{iid}.html"
            html_text = ""
            if html_path.is_file():
                try:
                    html_text = html_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    html_text = ""
            save_insight(iid, rec, html_report=html_text, root=resolved)
            summary["insights"] += 1
        if reports_dir.is_dir():
            for hpath in sorted(reports_dir.glob("*.html")):
                if get_insight_report(hpath.stem, root=resolved) is None:
                    try:
                        save_insight_report(
                            hpath.stem,
                            hpath.read_text(encoding="utf-8", errors="replace"),
                            root=resolved,
                        )
                    except OSError:
                        pass

    # 4) evaluations/ecom_daily/<day>（商品元数据 + 图片 BLOB）
    ecom_base = resolved / "evaluations" / "ecom_daily"
    if ecom_base.is_dir():
        for day_dir in sorted(p for p in ecom_base.iterdir() if p.is_dir() and p.name.isdigit()):
            day = day_dir.name
            manifest = _read_legacy_json(day_dir / "manifest.json", {})
            if isinstance(manifest, dict) and manifest:
                save_ecom_manifest(day, manifest, root=resolved)
            prog = _read_legacy_json(day_dir / "progress.json", {})
            if isinstance(prog, dict) and prog:
                set_ecom_progress(day, prog, root=resolved)
            for plat in ("amazon", "taobao", "jd"):
                pfile = day_dir / f"{plat}.jsonl"
                items = _read_legacy_jsonl(pfile)
                if items:
                    replace_ecom_items(day, plat, items, root=resolved)
                img_dir = day_dir / "images" / plat
                if img_dir.is_dir():
                    blobs: list[tuple[str, str, bytes]] = []
                    for img_path in img_dir.iterdir():
                        if not img_path.is_file():
                            continue
                        try:
                            raw = img_path.read_bytes()
                        except OSError:
                            continue
                        if raw:
                            blobs.append((img_path.name, _guess_content_type(img_path.name, raw), raw))
                    if blobs:
                        save_ecom_images_batch(day, plat, blobs, root=resolved)
                        summary["ecom_images"] += len(blobs)
            summary["ecom_days"] += 1

    # 5) evaluations/trend_daily/<form>/<day>/index.json & cache/trend/library_baseline_*.json
    trend_base = resolved / "evaluations" / "trend_daily"
    if trend_base.is_dir():
        for form_dir in sorted(p for p in trend_base.iterdir() if p.is_dir() and p.name.isdigit()):
            form = int(form_dir.name)
            for day_dir in sorted(p for p in form_dir.iterdir() if p.is_dir() and p.name.isdigit()):
                idx_payload = _read_legacy_json(day_dir / "index.json", None)
                if isinstance(idx_payload, dict) and idx_payload:
                    save_trend_index(form, day_dir.name, idx_payload, root=resolved)
                    summary["trend_indexes"] += 1

    cache_trend_dir = resolved / "cache" / "trend"
    if cache_trend_dir.is_dir():
        for bfile in sorted(cache_trend_dir.glob("library_baseline_*.json")):
            parts = bfile.stem.split("_")
            if parts and parts[-1].isdigit():
                bdata = _read_legacy_json(bfile, None)
                if isinstance(bdata, dict) and bdata:
                    save_trend_baseline(
                        int(parts[-1]),
                        str(bdata.get("source_signature") or ""),
                        bdata,
                        root=resolved,
                    )

    # 6) curated/discovery/hotspot/category_catalog_*.json
    cat_dir = resolved / "curated" / "discovery" / "hotspot"
    if cat_dir.is_dir():
        by_form: dict[int, Path] = {}
        for cfile in sorted(cat_dir.glob("category_catalog_*.json"), key=lambda p: p.stat().st_mtime):
            parts = cfile.stem.split("_")
            if len(parts) > 2 and parts[2].isdigit():
                by_form[int(parts[2])] = cfile
        for form, newest in by_form.items():
            cdata = _read_legacy_json(newest, None)
            if isinstance(cdata, dict) and cdata:
                save_catalog(form, cdata, root=resolved)
                summary["catalogs"] += 1

    # 7) cache/vlm_index/<form>（sixdim 与 elevendim）
    vlm_base = resolved / "cache" / "vlm_index"
    if vlm_base.is_dir():
        for form_dir in sorted(p for p in vlm_base.iterdir() if p.is_dir() and p.name.isdigit()):
            form = int(form_dir.name)
            # 十一维紧凑缓存
            eleven_file = form_dir / "eleven_dim.jsonl"
            eleven_meta_file = form_dir / "eleven_dim.meta.json"
            if eleven_file.is_file() and eleven_meta_file.is_file():
                emeta = _read_legacy_json(eleven_meta_file, {}) or {}
                sig = str(emeta.get("source_signature") or "")
                ver = sig.split("|", 1)[0] if "|" in sig else "default"
                if get_vlm_meta(form, ver, "elevendim", root=resolved) is None:
                    erows: dict[str, dict[str, list[str]]] = {}
                    for r in _read_legacy_jsonl(eleven_file):
                        cid = str(r.get("id") or "")
                        if cid and isinstance(r.get("d"), dict):
                            erows[cid] = r["d"]
                    if erows:
                        save_vlm_index(form, ver, "elevendim", sig, erows, emeta,
                                       replace_all=True, root=resolved)
                        summary["vlm_indexes"] += 1
            # 六维版本目录
            for ver_dir in sorted(p for p in form_dir.iterdir() if p.is_dir()):
                ver = ver_dir.name
                idx_file = ver_dir / "index.jsonl"
                mfile = ver_dir / "manifest.json"
                if idx_file.is_file() and mfile.is_file():
                    vmeta = _read_legacy_json(mfile, {}) or {}
                    sig = str(vmeta.get("source_signature") or "")
                    if get_vlm_meta(form, ver, "sixdim", root=resolved) is None:
                        vrows: dict[str, dict[str, list[str]]] = {}
                        for r in _read_legacy_jsonl(idx_file):
                            cid = str(r.get("id") or "")
                            if cid and isinstance(r.get("d"), dict):
                                vrows[cid] = r["d"]
                        if vrows:
                            save_vlm_index(form, ver, "sixdim", sig, vrows, vmeta,
                                           replace_all=True, root=resolved)
                            summary["vlm_indexes"] += 1

    # 8) evaluations/category_profile/<form>/<base_date>/<vlm_ver>/*.json
    prof_base = resolved / "evaluations" / "category_profile"
    if prof_base.is_dir():
        for form_dir in sorted(p for p in prof_base.iterdir() if p.is_dir() and p.name.isdigit()):
            form = int(form_dir.name)
            for base_dir in sorted(p for p in form_dir.iterdir() if p.is_dir()):
                bdate = base_dir.name
                for ver_dir in sorted(p for p in base_dir.iterdir() if p.is_dir()):
                    vver = ver_dir.name
                    existing_cnt, _ = get_profile_stats(form, bdate, vver, root=resolved)
                    if existing_cnt > 0:
                        continue
                    batch: list[tuple[str, dict[str, Any]]] = []
                    for pfile in ver_dir.glob("*.json"):
                        pdata = _read_legacy_json(pfile, None)
                        if isinstance(pdata, dict) and pdata.get("category_key"):
                            batch.append((str(pdata["category_key"]), pdata))
                    if batch:
                        save_category_profiles_batch(form, bdate, vver, batch, root=resolved)
                        summary["profiles"] += len(batch)

    # 9) cache/map_selection/*.json
    msel_dir = resolved / "cache" / "map_selection"
    if msel_dir.is_dir():
        conn = connect_cache(resolved)
        batch_rows = []
        for cfile in msel_dir.glob("*.json"):
            cdata = _read_legacy_json(cfile, None)
            if isinstance(cdata, dict) and isinstance(cdata.get("result"), dict):
                batch_rows.append((
                    cfile.stem,
                    str(cdata.get("schema") or "map-selection-cache-v1"),
                    str(cdata.get("model") or ""),
                    float(cdata.get("created_at") or 0.0),
                    _dumps(cdata["result"]),
                ))
        if batch_rows:
            with tx(conn):
                conn.executemany(
                    "INSERT OR REPLACE INTO map_select_cache"
                    "(cache_key, schema_version, model, created_at, result_json) "
                    "VALUES (?, ?, ?, ?, ?)",
                    batch_rows,
                )
            summary["map_cache"] += len(batch_rows)

    # 10) 可选清理已迁移的热点旧目录（不动 creative_derive / users / shared / data_link.json）
    if remove_legacy:
        legacy_targets = [
            resolved / "hotspot_schedule.json",
            resolved / "hotspot_daily",
            resolved / "insight",
            resolved / "evaluations" / "ecom_daily",
            resolved / "evaluations" / "trend_daily",
            resolved / "evaluations" / "category_profile",
            resolved / "curated" / "discovery" / "hotspot",
            resolved / "cache" / "vlm_index",
            resolved / "cache" / "trend",
            resolved / "cache" / "map_selection",
        ]
        for target in legacy_targets:
            if not target.exists():
                continue
            try:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
                summary["removed_paths"].append(str(target))
            except OSError:
                continue
        for parent in (resolved / "evaluations", resolved / "curated" / "discovery",
                       resolved / "curated", resolved / "cache"):
            try:
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass

    return summary
