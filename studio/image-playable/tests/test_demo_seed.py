"""Tests for the sanitized demo seed initializer, schema compatibility, and zero-leakage guarantees."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import sys
from pathlib import Path

from scripts.check_oss_hygiene import scan_text as hygiene_scan_text
from scripts.init_demo_data import DEFAULT_FIXTURES, init_demo_data, maybe_init_demo_data

REPO_ROOT = Path(__file__).resolve().parents[1]
MAX_FIXTURES_BYTES = 500 * 1024

EXPECTED_COUNTS: dict[str, dict[str, int]] = {
    "users.db": {
        "t_users": 1,
        "t_sessions": 0,
        "t_user_activity_daily": 0,
        "t_user_events": 0,
        "t_api_keys": 0,
    },
    "session_index.db": {
        "chat_sessions": 4,
        "session_usage": 4,
        "skill_usage": 8,
    },
    "assets.db": {
        "assets": 23,
        "asset_sync_state": 1,
    },
    "trace.db": {
        "turns": 4,
        "llm_calls": 7,
        "tool_calls": 30,
        "trace_sync": 4,
    },
    "hotspot.db": {
        "hotspot_days": 1,
        "hotspot_events": 12,
        "hotspot_analysis": 12,
        "hotspot_mappings": 12,
        "hotspot_insights": 0,
        "ecom_days": 1,
        "ecom_items": 12,
        "trend_indexes": 1,
        "kv_config": 5,
        "leases": 0,
        "routine_logs": 0,
        "routine_runs": 0,
    },
}

EXPECTED_SESSIONS = 4

GENERIC_DEMO_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_ipv4", re.compile(r"\b(?:10|21|9)\.\d+\.\d+\.\d+\b")),
    ("internal_subnet_11_168", re.compile(r"\b11\.168\.\d+\.\d+\b")),
    ("api_key_prefix", re.compile(r"\b(?:sk-|e2b_|AKID)")),
    ("wecom_zh", re.compile(r"企业微信")),
    ("double_brand_typo", re.compile(r"AdAdCreativeBuddy")),
]

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.(?:com|cn)", re.IGNORECASE)


def _scan_text(text: str, location: str, findings: list[str]) -> None:
    if not text:
        return
    findings.extend(hygiene_scan_text(text, rel=location))
    for name, pattern in GENERIC_DEMO_FORBIDDEN_PATTERNS:
        m = pattern.search(text)
        if m:
            snippet = text[max(0, m.start() - 25) : min(len(text), m.end() + 25)].replace("\n", " ")
            findings.append(f"[{name}] in {location}: {snippet!r}")
    for m in EMAIL_RE.finditer(text):
        email = m.group(0).lower()
        if email != "demo@example.com":
            findings.append(f"[non_demo_email] in {location}: {email!r}")


def _verify_pbkdf2(password: str, stored: str) -> bool:
    algo_tag, iters_s, salt_hex, hash_hex = stored.split("$", 3)
    if algo_tag != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s))
    return hmac.compare_digest(dk, bytes.fromhex(hash_hex))


def test_demo_fixtures_size_and_sanitization() -> None:
    assert DEFAULT_FIXTURES.is_file(), f"Missing {DEFAULT_FIXTURES}"
    raw_bytes = DEFAULT_FIXTURES.read_bytes()
    assert len(raw_bytes) < MAX_FIXTURES_BYTES, (
        f"demo_fixtures.json too large: {len(raw_bytes)} bytes (limit {MAX_FIXTURES_BYTES})"
    )
    findings: list[str] = []
    _scan_text(raw_bytes.decode("utf-8"), "data/demo/demo_fixtures.json", findings)
    assert not findings, f"Sanitization violations in demo_fixtures.json: {findings[:10]}"


def test_demo_seed_idempotency_and_zero_leakage(tmp_path: Path) -> None:
    data_root = tmp_path / "demo_data"

    # 1. Fresh initialization via maybe_init_demo_data
    res1 = maybe_init_demo_data(data_root)
    assert res1["status"] == "initialized"

    # 2. Idempotency via maybe_init_demo_data and init_demo_data(force=False)
    res2 = maybe_init_demo_data(data_root)
    assert res2["status"] == "skipped"
    res3 = init_demo_data(data_root, force=False)
    assert res3["status"] == "skipped"

    # 3. Force overwrite
    res4 = init_demo_data(data_root, force=True)
    assert res4["status"] == "initialized"

    state_dir = data_root / "state"
    sessions_dir = data_root / "sessions"
    findings: list[str] = []

    # 4. Verify every SQLite DB, table row count, and cell
    for db_name, expected_tables in EXPECTED_COUNTS.items():
        db_path = state_dir / db_name
        assert db_path.is_file(), f"Missing DB: {db_path}"
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            actual_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            assert actual_tables == set(expected_tables.keys()), (
                f"{db_name} tables mismatch: actual={sorted(actual_tables)} expected={sorted(expected_tables)}"
            )
            for table, expected_cnt in expected_tables.items():
                rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
                assert len(rows) == expected_cnt, (
                    f"{db_name}.{table}: expected {expected_cnt} rows, got {len(rows)}"
                )
                for r_idx, row in enumerate(rows):
                    for col in row.keys():
                        val = row[col]
                        if isinstance(val, str):
                            _scan_text(val, f"{db_name}.{table}[{r_idx}].{col}", findings)

            if db_name == "users.db":
                u = conn.execute("SELECT * FROM t_users").fetchone()
                assert u["username"] == "demo"
                assert u["status"] == "approved"
                assert u["is_admin"] == 1
                assert _verify_pbkdf2("demo123456", u["password_hash"])
            elif db_name == "assets.db":
                for a in conn.execute("SELECT id, user_id, user_name, url, thumb_url, cos_key, cos_url FROM assets"):
                    assert a["user_id"] == "demo" and a["user_name"] == "demo"
                    assert a["cos_key"] == "" and a["cos_url"] == ""
                    assert a["url"].startswith("/static/assets/home/v10/")
                    assert a["thumb_url"].startswith("/static/assets/home/v10/")
                    assert (REPO_ROOT / a["url"].lstrip("/")).is_file(), f"Missing static file: {a['url']}"
            elif db_name == "session_index.db":
                for s in conn.execute("SELECT session_id, user_id, is_public FROM chat_sessions"):
                    assert s["user_id"] == "demo"
                    assert s["is_public"] == 1
                    assert (sessions_dir / f"{s['session_id']}.json").is_file()
        finally:
            conn.close()

    # 5. Verify session JSON files
    session_jsons = sorted(sessions_dir.glob("*.json"))
    assert len(session_jsons) == EXPECTED_SESSIONS
    for sf in session_jsons:
        text = sf.read_text(encoding="utf-8")
        _scan_text(text, f"sessions/{sf.name}", findings)
        data = json.loads(text)
        assert data.get("user_id") == "demo"
        assert data.get("ags_sandbox_id", "") == ""
        assert len(data.get("messages") or []) >= 5

    # 6. cache.db must not be seeded
    assert not (state_dir / "cache.db").exists()
    assert not findings, f"Leakage findings: {findings[:10]}"


def test_demo_seed_server_module_compatibility(tmp_path: Path) -> None:
    """Verify seeded DBs & sessions load cleanly through refactored server modules."""
    data_root = tmp_path / "compat_data"
    res = init_demo_data(data_root, force=True)
    assert res["status"] == "initialized"

    state_dir = data_root / "state"
    sessions_dir = data_root / "sessions"

    # SessionManager + SessionIndex
    from server.agent.manifest import build_default_manifest
    from server.agent.session import SessionManager
    from server.agent.session_index import SessionIndex
    from server.skills_registry.loader import load_skill_refs

    sm = SessionManager(store_dir=sessions_dir)
    sm.load_from_disk(lambda: build_default_manifest(load_skill_refs()))
    assert len(sm.list_all()) == EXPECTED_SESSIONS

    sidx = SessionIndex(state_dir / "session_index.db")
    assert len(sidx.list_for_user("demo")) == EXPECTED_SESSIONS
    assert len(sidx.list_for_user("default")) == EXPECTED_SESSIONS  # is_public=1

    # AssetIndex (23 rows in assets.db; 20 gallery-visible: 18 image + 1 nine_grid + 1 playable)
    from server.agent.asset_index import AssetIndex

    aidx = AssetIndex(state_dir / "assets.db")
    assert aidx.total(user_name="demo") == 20
    assert aidx.total(user_name=("default", "demo")) == 20
    assert len(aidx.list_assets(user_name=("default", "demo"), limit=50)) == 20

    # TraceIndex
    from server.agent.trace_index import TraceIndex

    tidx = TraceIndex(state_dir / "trace.db")
    listed = tidx.list_sessions({}, limit=20)
    assert listed["total"] == 4
    stats = tidx.stats({})
    assert stats["summary"]["turns"] == 4

    # Auth password check
    from server.auth import verify_password

    conn = sqlite3.connect(str(state_dir / "users.db"))
    try:
        pw_hash = conn.execute("SELECT password_hash FROM t_users WHERE username='demo'").fetchone()[0]
    finally:
        conn.close()
    assert verify_password("demo123456", pw_hash)

    # Hotspot DB compatibility
    hs_scripts = REPO_ROOT / ".codebuddy" / "skills" / "hotspot-fetch" / "scripts"
    if str(hs_scripts) not in sys.path:
        sys.path.insert(0, str(hs_scripts))
    import hotspot_db  # type: ignore[import-not-found]

    dates = hotspot_db.list_hotspot_dates(root=state_dir)
    assert len(dates) == 1
    assert len(hotspot_db.get_events(dates[0], root=state_dir)) == 12
    assert len(hotspot_db.list_ecom_dates(root=state_dir)) == 1
    hotspot_db.close_thread_connections()
