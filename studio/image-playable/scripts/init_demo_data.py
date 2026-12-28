#!/usr/bin/env python3
"""Idempotent initializer for the AdCreativeBuddy open-source demo dataset.

Creates the 5 SQLite databases under ``<data-root>/state/`` and session JSON
files under ``<data-root>/sessions/`` from ``data/demo/demo_fixtures.json``
using only the Python 3.11+ standard library.

Usage:
    python3 scripts/init_demo_data.py
    python3 scripts/init_demo_data.py --data-root ./var
    python3 scripts/init_demo_data.py --data-root ./var --force
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES = REPO_ROOT / "data" / "demo" / "demo_fixtures.json"

USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS t_users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    status         TEXT NOT NULL,
    is_admin       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    approved_at    TEXT,
    approved_by    INTEGER,
    note           TEXT,
    last_active_at TEXT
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

CREATE TABLE IF NOT EXISTS t_user_activity_daily (
    date_local  TEXT NOT NULL,
    user_id     INTEGER NOT NULL,
    hit_count   INTEGER NOT NULL DEFAULT 0,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (date_local, user_id)
);
CREATE INDEX IF NOT EXISTS ix_activity_date ON t_user_activity_daily(date_local);
CREATE INDEX IF NOT EXISTS ix_activity_user ON t_user_activity_daily(user_id);

CREATE TABLE IF NOT EXISTS t_user_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL,
    event_type        TEXT NOT NULL,
    cluster_id        TEXT,
    example_key       TEXT,
    knowledge_version TEXT,
    extra             TEXT,
    created_at        TEXT NOT NULL,
    ip                TEXT,
    ua                TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_user ON t_user_events(user_id);
CREATE INDEX IF NOT EXISTS ix_events_type ON t_user_events(event_type);
CREATE INDEX IF NOT EXISTS ix_events_created ON t_user_events(created_at);
CREATE INDEX IF NOT EXISTS ix_events_cluster ON t_user_events(cluster_id);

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
CREATE INDEX IF NOT EXISTS ix_api_keys_user ON t_api_keys(user_id);
"""

SESSION_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id     TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    title          TEXT,
    message_count  INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL,
    last_activity  REAL NOT NULL,
    is_public      INTEGER NOT NULL DEFAULT 0,
    auto_mode      INTEGER NOT NULL DEFAULT 0,
    llm_model      TEXT,
    image_model    TEXT,
    video_model    TEXT,
    vision_model   TEXT,
    allowed_skills TEXT,
    indexed_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_sessions_user ON chat_sessions(user_id, last_activity DESC);
CREATE INDEX IF NOT EXISTS ix_chat_sessions_activity ON chat_sessions(last_activity DESC);

CREATE TABLE IF NOT EXISTS skill_usage (
    skill      TEXT PRIMARY KEY,
    uses       INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS session_usage (
    session_id              TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL DEFAULT '',
    total_input_tokens      INTEGER NOT NULL DEFAULT 0,
    total_output_tokens     INTEGER NOT NULL DEFAULT 0,
    total_cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens            INTEGER NOT NULL DEFAULT 0,
    total_cost_usd          REAL NOT NULL DEFAULT 0,
    cost_available          INTEGER NOT NULL DEFAULT 0,
    cost_complete           INTEGER NOT NULL DEFAULT 0,
    cost_unavailable_calls  INTEGER NOT NULL DEFAULT 0,
    calls                   INTEGER NOT NULL DEFAULT 0,
    model_details           TEXT NOT NULL DEFAULT '{}',
    token_details           TEXT NOT NULL DEFAULT '[]',
    updated_at              REAL NOT NULL,
    total_cost_cny          REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_session_usage_user ON session_usage(user_id, updated_at DESC);
"""

ASSETS_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    source_key  TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,
    media_type  TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL,
    thumb_url   TEXT NOT NULL DEFAULT '',
    user_id     TEXT NOT NULL DEFAULT '',
    user_name   TEXT NOT NULL DEFAULT '',
    session_id  TEXT NOT NULL DEFAULT '',
    message_idx INTEGER,
    skill       TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'visible',
    meta_json   TEXT NOT NULL DEFAULT '{}',
    cos_key     TEXT NOT NULL DEFAULT '',
    cos_url     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_assets_feed ON assets(status, kind, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_assets_user ON assets(user_name, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_assets_source ON assets(source, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_assets_session ON assets(session_id);

CREATE TABLE IF NOT EXISTS asset_sync_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""

TRACE_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    turn_id               TEXT PRIMARY KEY,
    session_id            TEXT NOT NULL,
    user_id               TEXT NOT NULL DEFAULT '',
    turn_index            INTEGER NOT NULL DEFAULT 0,
    user_message_idx      INTEGER,
    assistant_message_idx INTEGER,
    started_at            REAL NOT NULL DEFAULT 0,
    ended_at              REAL NOT NULL DEFAULT 0,
    elapsed_ms            INTEGER NOT NULL DEFAULT 0,
    status                TEXT NOT NULL DEFAULT 'ok',
    model                 TEXT NOT NULL DEFAULT '',
    route                 TEXT NOT NULL DEFAULT '',
    skill                 TEXT NOT NULL DEFAULT '',
    title                 TEXT NOT NULL DEFAULT '',
    user_text             TEXT NOT NULL DEFAULT '',
    tool_count            INTEGER NOT NULL DEFAULT 0,
    llm_calls             INTEGER NOT NULL DEFAULT 0,
    tool_wall_ms          INTEGER NOT NULL DEFAULT 0,
    tool_ms               INTEGER NOT NULL DEFAULT 0,
    wait_user_ms          INTEGER NOT NULL DEFAULT 0,
    llm_call_ms           INTEGER NOT NULL DEFAULT 0,
    llm_ttft_ms           INTEGER NOT NULL DEFAULT 0,
    input_tokens          INTEGER NOT NULL DEFAULT 0,
    output_tokens         INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens     INTEGER NOT NULL DEFAULT 0,
    media_input_tokens    INTEGER NOT NULL DEFAULT 0,
    media_output_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_usd              REAL NOT NULL DEFAULT 0,
    error                 TEXT NOT NULL DEFAULT '',
    updated_at            REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_turns_started ON turns(started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_session ON turns(session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_user ON turns(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_skill ON turns(skill, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_turns_model ON turns(model, started_at DESC);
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
    session_id         TEXT PRIMARY KEY,
    last_assistant_idx INTEGER NOT NULL DEFAULT -1,
    updated_at         REAL NOT NULL
);
"""

HOTSPOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS hotspot_days (
    date          TEXT PRIMARY KEY,
    status        TEXT NOT NULL DEFAULT 'unknown',
    manifest_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hotspot_events (
    date            TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    seq             INTEGER NOT NULL DEFAULT 0,
    title           TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    heat_percentile REAL NOT NULL DEFAULT 0.0,
    event_level     TEXT NOT NULL DEFAULT 'C',
    payload_json    TEXT NOT NULL,
    PRIMARY KEY (date, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_events_date_seq ON hotspot_events(date, seq);

CREATE TABLE IF NOT EXISTS hotspot_analysis (
    date         TEXT NOT NULL,
    event_id     TEXT NOT NULL,
    borrowable   INTEGER,
    confidence   TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    updated_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (date, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_analysis_date ON hotspot_analysis(date);

CREATE TABLE IF NOT EXISTS hotspot_mappings (
    date         TEXT NOT NULL,
    form         INTEGER NOT NULL DEFAULT 2277,
    event_id     TEXT NOT NULL,
    seq          INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    updated_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (date, form, event_id)
);
CREATE INDEX IF NOT EXISTS idx_hotspot_mappings_date_form ON hotspot_mappings(date, form, seq);

CREATE TABLE IF NOT EXISTS hotspot_insights (
    insight_id   TEXT PRIMARY KEY,
    date         TEXT NOT NULL DEFAULT '',
    event_id     TEXT NOT NULL DEFAULT '',
    category_key TEXT NOT NULL DEFAULT '',
    form         INTEGER NOT NULL DEFAULT 2277,
    status       TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    html_report  TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_hotspot_insights_event ON hotspot_insights(event_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS ecom_days (
    date          TEXT PRIMARY KEY,
    manifest_json TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ecom_items (
    date            TEXT NOT NULL,
    platform        TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    seq             INTEGER NOT NULL DEFAULT 0,
    group_name      TEXT NOT NULL DEFAULT '',
    rank            INTEGER NOT NULL DEFAULT 0,
    heat_percentile REAL NOT NULL DEFAULT 0.0,
    payload_json    TEXT NOT NULL,
    PRIMARY KEY (date, platform, event_id)
);
CREATE INDEX IF NOT EXISTS idx_ecom_items_date_plat ON ecom_items(date, platform, seq);

CREATE TABLE IF NOT EXISTS trend_indexes (
    form           INTEGER NOT NULL,
    snapshot_date  TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '',
    payload_json   TEXT NOT NULL,
    built_at       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (form, snapshot_date)
);

CREATE TABLE IF NOT EXISTS kv_config (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leases (
    name        TEXT PRIMARY KEY,
    owner_pid   INTEGER NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS routine_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    date       TEXT NOT NULL,
    source     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routine_logs_date_source ON routine_logs(date, source, id);

CREATE TABLE IF NOT EXISTS routine_runs (
    batch_id     TEXT PRIMARY KEY,
    date         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'pull',
    trigger      TEXT NOT NULL DEFAULT 'schedule',
    status       TEXT NOT NULL DEFAULT '',
    started_at   TEXT NOT NULL DEFAULT '',
    finished_at  TEXT NOT NULL DEFAULT '',
    elapsed_s    REAL NOT NULL DEFAULT 0.0,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routine_runs_date ON routine_runs(date, started_at);
"""

DB_SCHEMAS: dict[str, str] = {
    "users.db": USERS_SCHEMA,
    "session_index.db": SESSION_INDEX_SCHEMA,
    "assets.db": ASSETS_SCHEMA,
    "trace.db": TRACE_SCHEMA,
    "hotspot.db": HOTSPOT_SCHEMA,
}

DB_SECTION_KEYS: dict[str, str] = {
    "users.db": "users_db",
    "session_index.db": "session_index_db",
    "assets.db": "assets_db",
    "trace.db": "trace_db",
    "hotspot.db": "hotspot_db",
}


def _default_data_root() -> Path:
    raw = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (REPO_ROOT / "var").resolve()


def _resolve_hotspot_db_dir(state_dir: Path, hotspot_db_root: Path | None = None) -> Path:
    if hotspot_db_root is not None:
        return Path(hotspot_db_root).expanduser().resolve()
    raw = (
        os.environ.get("ADCREATIVEBUDDY_HOTSPOT_DB_ROOT")
        or os.environ.get("HOTSPOT_DB_ROOT")
        or ""
    ).strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return state_dir


def _serialize_cell(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def _insert_rows(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    cols = list(rows[0].keys())
    col_sql = ", ".join(f'"{c}"' for c in cols)
    placeholders = ", ".join("?" for _ in cols)
    sql = f'INSERT OR REPLACE INTO "{table}" ({col_sql}) VALUES ({placeholders})'
    values = [tuple(_serialize_cell(row.get(c)) for c in cols) for row in rows]
    conn.executemany(sql, values)
    return len(values)


def _db_target_path(db_name: str, state_dir: Path, hotspot_dir: Path) -> Path:
    if db_name == "hotspot.db":
        return hotspot_dir / db_name
    return state_dir / db_name


def _is_already_initialized(data_root: Path, hotspot_dir: Path) -> bool:
    state_dir = data_root / "state"
    sessions_dir = data_root / "sessions"
    if not state_dir.is_dir() or not sessions_dir.is_dir():
        return False
    expected_dbs = [_db_target_path(name, state_dir, hotspot_dir) for name in DB_SCHEMAS]
    if not all(p.is_file() and p.stat().st_size > 0 for p in expected_dbs):
        return False
    return (state_dir / ".demo_seed_initialized").is_file() or any(sessions_dir.glob("*.json"))


def _remove_db_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(f"{db_path}{suffix}")
        if p.exists():
            p.unlink()


def init_demo_data(
    data_root: Path,
    fixtures_path: Path = DEFAULT_FIXTURES,
    force: bool = False,
    hotspot_db_root: Path | None = None,
) -> dict[str, Any]:
    """Initialize ``data_root`` with all 5 SQLite DBs and session JSONs."""
    data_root = Path(data_root).expanduser().resolve()
    fixtures_path = Path(fixtures_path).expanduser().resolve()
    if not fixtures_path.is_file():
        raise FileNotFoundError(f"Demo fixtures file not found: {fixtures_path}")

    state_dir = data_root / "state"
    hotspot_dir = _resolve_hotspot_db_dir(state_dir, hotspot_db_root)

    if _is_already_initialized(data_root, hotspot_dir) and not force:
        return {
            "status": "skipped",
            "data_root": str(data_root),
            "reason": "already_initialized (pass --force to reinitialize)",
        }

    fixture = json.loads(fixtures_path.read_text(encoding="utf-8"))
    sessions_dir = data_root / "sessions"
    state_dir.mkdir(parents=True, exist_ok=True)
    hotspot_dir.mkdir(parents=True, exist_ok=True)
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (data_root / "workspaces").mkdir(parents=True, exist_ok=True)
    (data_root / "uploads").mkdir(parents=True, exist_ok=True)
    (data_root / "memory").mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "status": "initialized",
        "data_root": str(data_root),
        "hotspot_db_root": str(hotspot_dir),
        "databases": {},
        "sessions": 0,
    }

    for db_name, schema_sql in DB_SCHEMAS.items():
        db_path = _db_target_path(db_name, state_dir, hotspot_dir)
        if force:
            _remove_db_files(db_path)

        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(schema_sql)

            section = fixture.get(DB_SECTION_KEYS[db_name], {})
            table_counts: dict[str, int] = {}
            for table_name, rows in section.items():
                if not isinstance(rows, list):
                    continue
                table_counts[table_name] = _insert_rows(conn, table_name, rows)
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            summary["databases"][db_name] = table_counts
        finally:
            conn.close()

    if force:
        for old_json in sessions_dir.glob("*.json"):
            old_json.unlink()

    sessions = fixture.get("sessions") or {}
    for sid, payload in sessions.items():
        target = sessions_dir / f"{sid}.json"
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary["sessions"] += 1

    marker = state_dir / ".demo_seed_initialized"
    marker.write_text(
        json.dumps(
            {
                "schema_version": fixture.get("meta", {}).get("schema_version", "adcreativebuddy-demo-seed-v1"),
                "fixtures": fixtures_path.name,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return summary


def maybe_init_demo_data(
    data_root: Path | None = None,
    fixtures_path: Path = DEFAULT_FIXTURES,
    hotspot_db_root: Path | None = None,
) -> dict[str, Any]:
    """Run ``init_demo_data`` only when ``<data_root>/state/session_index.db`` does not exist yet."""
    target_root = Path(data_root).expanduser().resolve() if data_root is not None else _default_data_root()
    session_index_db = target_root / "state" / "session_index.db"
    if session_index_db.is_file() and session_index_db.stat().st_size > 0:
        return {
            "status": "skipped",
            "data_root": str(target_root),
            "reason": "session_index.db already exists",
        }
    return init_demo_data(
        target_root,
        fixtures_path=fixtures_path,
        force=False,
        hotspot_db_root=hotspot_db_root,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently initialize AdCreativeBuddy demo databases and sessions."
    )
    parser.add_argument(
        "--data-root",
        default=None,
        type=Path,
        help="Target data root directory (defaults to $ADCREATIVEBUDDY_DATA_ROOT or ./var).",
    )
    parser.add_argument(
        "--hotspot-db-root",
        default=None,
        type=Path,
        help="Optional override directory for hotspot.db (defaults to $ADCREATIVEBUDDY_HOTSPOT_DB_ROOT or <data-root>/state).",
    )
    parser.add_argument(
        "--fixtures",
        default=DEFAULT_FIXTURES,
        type=Path,
        help=f"Path to demo_fixtures.json (default: {DEFAULT_FIXTURES}).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing demo databases and session files.",
    )
    args = parser.parse_args(argv)

    target_root = args.data_root if args.data_root is not None else _default_data_root()
    result = init_demo_data(
        target_root,
        fixtures_path=args.fixtures,
        force=args.force,
        hotspot_db_root=args.hotspot_db_root,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
