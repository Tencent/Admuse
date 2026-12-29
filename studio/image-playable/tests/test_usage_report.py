"""Regression: SessionIndex.usage_report() aggregation (admin 用户消费).

Run: python3 tests/test_usage_report.py

Covers month/day bucketing, per-user totals, session created/active counts,
cost accumulation and the "missing price" counter.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from server.agent.session_index import SessionIndex  # noqa: E402

TZ = timezone(timedelta(hours=8))


def ts(y, m, d, hh=12):
    return datetime(y, m, d, hh, tzinfo=TZ).timestamp()


def iso(ts_value: float) -> str:
    return datetime.fromtimestamp(ts_value, TZ).isoformat()


def insert_usage(idx: SessionIndex, *, sid: str, user: str, events: list[dict]) -> None:
    calls = len(events)
    total_in = sum(int(e.get("input_tokens") or 0) for e in events)
    total_out = sum(int(e.get("output_tokens") or 0) for e in events)
    total = sum(int(e.get("total_tokens") or 0) for e in events)
    cost = sum(float(e.get("cost_cny") or 0.0) for e in events if e.get("cost_cny") is not None)
    missing = sum(1 for e in events if e.get("cost_cny") is None)
    with idx._lock:  # test-only direct write
        idx._conn().execute(
            """INSERT OR REPLACE INTO session_usage
               (session_id, user_id, total_input_tokens, total_output_tokens,
                total_cache_read_tokens, total_tokens, total_cost_cny, total_cost_usd,
                cost_available, cost_complete, cost_unavailable_calls, calls,
                model_details, token_details, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, user, total_in, total_out, 0, total, cost, 0.0, 1,
             0 if missing else 1, missing, calls, "{}",
             json.dumps(events, ensure_ascii=False), max(e["at"] for e in events)))
        idx._conn().commit()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="usage-report-")
    idx = SessionIndex(Path(tmp) / "index.db")

    idx.upsert({
        "session_id": "s-a1", "user_id": "alice", "title": "a1", "message_count": 2,
        "created_at": ts(2026, 10, 1), "last_activity": ts(2026, 11, 2),
        "is_public": 0, "auto_mode": 1, "llm_model": "", "image_model": "",
        "video_model": "", "vision_model": "", "allowed_skills": "[]", "indexed_at": 0,
    })
    idx.upsert({
        "session_id": "s-b1", "user_id": "bob", "title": "b1", "message_count": 2,
        "created_at": ts(2026, 11, 3), "last_activity": ts(2026, 11, 3),
        "is_public": 0, "auto_mode": 1, "llm_model": "", "image_model": "",
        "video_model": "", "vision_model": "", "allowed_skills": "[]", "indexed_at": 0,
    })
    insert_usage(idx, sid="s-a1", user="alice", events=[
        {"at": ts(2026, 10, 15), "input_tokens": 100, "output_tokens": 10,
         "total_tokens": 110, "cost_cny": 0.5},
        {"at": ts(2026, 11, 2), "input_tokens": 200, "output_tokens": 20,
         "total_tokens": 220, "cost_cny": 1.0},
    ])
    insert_usage(idx, sid="s-b1", user="bob", events=[
        {"at": ts(2026, 11, 3), "input_tokens": 50, "output_tokens": 5,
         "total_tokens": 55, "cost_cny": None},
    ])

    start = ts(2026, 10, 1, 0)
    end = ts(2026, 12, 1, 0)

    month = idx.usage_report(start_ts=start, end_ts=end, granularity="month",
                             tz_offset_hours=8)
    a = month["alice"]["totals"]
    b = month["bob"]["totals"]
    assert a["calls"] == 2 and a["total_tokens"] == 330, a
    assert abs(a["cost_cny"] - 1.5) < 1e-9, a
    assert a["sessions_created"] == 1 and a["sessions_active"] == 1, a
    assert set(month["alice"]["periods"]) == {"2026-10", "2026-11"}, month["alice"]["periods"]
    assert month["alice"]["periods"]["2026-10"]["total_tokens"] == 110
    assert b["calls"] == 1 and b["cost_unavailable_calls"] == 1, b
    assert b["cost_cny"] == 0.0 and b["cost_complete"] == 0, b

    day = idx.usage_report(start_ts=start, end_ts=end, granularity="day",
                           tz_offset_hours=8)
    assert day["alice"]["periods"]["2026-10-15"]["calls"] == 1
    assert day["alice"]["periods"]["2026-11-02"]["calls"] == 1
    assert day["bob"]["periods"]["2026-11-03"]["cost_unavailable_calls"] == 1

    # 区间外的事件被忽略
    narrow = idx.usage_report(start_ts=ts(2026, 11, 1, 0), end_ts=ts(2026, 11, 3, 0),
                              granularity="day", tz_offset_hours=8)
    assert narrow["alice"]["totals"]["calls"] == 1, narrow["alice"]
    assert "bob" not in narrow or narrow["bob"]["totals"]["calls"] == 0

    print("usage_report checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
