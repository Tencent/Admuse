"""创作资产索引 / API / studio 字段回归测试。

Run:  python3 tests/test_assets.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

TMP = Path(tempfile.mkdtemp(prefix="wbt-assets-"))
os.environ["ADCREATIVEBUDDY_DATA_ROOT"] = str(TMP)
os.environ["ADCREATIVEBUDDY_ASSET_INDEX_DB"] = str(TMP / "state" / "assets.db")
os.environ["AUTH_DISABLED"] = "1"
os.environ["AUTH_DISABLED_ADMIN"] = "1"
os.environ["ADCREATIVEBUDDY_DISABLE_ASSET_BACKFILL"] = "1"

failures: list[str] = []


def check(name, fn):
    try:
        fn()
        print(f"PASS {name}")
    except Exception:
        failures.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()


def _session(sid="sess-a", user="alice", allowed=None):
    return SimpleNamespace(id=sid, user_id=user, allowed_skills=allowed or [],
                           messages=[])


def _msg(idx=1, artifacts=None, ts=1700000000.0):
    return SimpleNamespace(idx=idx, role="assistant", created_at=ts,
                           artifacts=artifacts or [])


def case_index_record_and_filter():
    from server.agent.asset_index import AssetIndex
    idx = AssetIndex(TMP / "state" / "assets.db")
    s = _session()
    m = _msg(artifacts=[
        {"type": "image", "url": "https://cdn.example.com/a.png", "source_tool": "image_generate"},
        {"type": "video", "url": "https://cdn.example.com/a.mp4"},
        {"type": "html", "url": "/api/chat/sessions/sess-a/files?path=/workspace/outputs/a.html",
         "path": "/workspace/outputs/a.html", "mirror_url": "https://cos.example.com/a.html"},
        {"type": "nine_grid", "display_id": "d1", "rows": [
            [{"url": "https://cdn.example.com/g1.png", "status": "ready"},
             {"url": "https://cdn.example.com/g2.png", "status": "ready"},
             {"status": "empty"}],
        ]},
        {"type": "markdown", "url": "/api/chat/sessions/sess-a/files?path=/workspace/outputs/a.md"},
    ])
    n = idx.record_message(s, m)
    assert n == 5, n
    assert idx.total(kind="image") == 2       # image + nine_grid
    assert idx.total(kind="playable") == 1
    assert idx.total(kind="video") == 1
    assert idx.total(kind="all") == 4         # markdown 不入画廊
    # 重复记录不增加
    idx.record_message(s, m)
    assert idx.total(kind="all") == 4
    # nine_grid 缩略图取首格
    grid = next(a for a in idx.list_assets(kind="image") if a["kind"] == "nine_grid")
    assert grid["thumb_url"].endswith("g1.png"), grid


def case_hidden_not_resurrected():
    from server.agent.asset_index import AssetIndex
    idx = AssetIndex()
    item = idx.list_assets(kind="image")[0]
    assert idx.set_status(item["id"], "hidden")
    assert idx.get_asset(item["id"])["status"] == "hidden"
    assert idx.total(kind="all") == 3
    # 再次记录同一消息不能把它复活
    s = _session()
    m = _msg(artifacts=[{"type": "image", "url": item["url"]}])
    idx.record_message(s, m)
    assert idx.get_asset(item["id"])["status"] == "hidden"
    assert idx.set_status(item["id"], "visible")


def case_backfill_dedupe():
    from server.agent.asset_index import AssetIndex
    idx = AssetIndex(TMP / "state" / "backfill.db")
    art = {"type": "image", "url": "https://cdn.example.com/same.png"}
    sessions = [_session("s1"), _session("s2")]
    for s in sessions:
        s.messages = [_msg(1, [art])]
    res = idx.backfill_sessions(sessions)
    assert res["assets"] == 1, res
    assert res["inserted"] == 1, res
    res2 = idx.backfill_sessions(sessions)
    assert res2["inserted"] == 0, res2


def case_api_and_admin():
    from fastapi.testclient import TestClient

    from server.agent.asset_index import get_asset_index
    from server.app import app

    idx = get_asset_index()
    s = _session("sess-api", "default")
    idx.record_message(s, _msg(2, [
        {"type": "image", "url": "https://cdn.example.com/api.png"},
        {"type": "html", "url": "/api/chat/sessions/sess-api/files?path=/workspace/outputs/x.html"},
    ]))
    # 他人资产不应出现在当前用户列表里
    idx.record_message(_session("sess-other", "bob"), _msg(3, [
        {"type": "image", "url": "https://cdn.example.com/other.png"},
    ]))
    client = TestClient(app)
    r = client.get("/api/assets?limit=50")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] >= 2
    assert data["can_manage"] is True
    assert all(a["user_name"] == "default" for a in data["assets"])
    assert any(a["kind"] == "playable" for a in data["assets"])
    r_img = client.get("/api/assets?kind=image&q=api.png")
    assert r_img.status_code == 200
    assert r_img.json()["total"] >= 1
    target = r_img.json()["assets"][0]["id"]
    r_hide = client.patch(f"/api/assets/{target}", json={"status": "hidden"})
    assert r_hide.status_code == 200, r_hide.text
    assert all(a["id"] != target for a in client.get("/api/assets?limit=100").json()["assets"])
    r_del = client.delete(f"/api/assets/{target}")
    assert r_del.status_code == 200, r_del.text
    assert client.get(f"/api/assets/{target}").status_code == 404


def case_skill_studio_fields():
    from server.skills_registry.loader import load_skills
    names = {"ad-ecommerce-set", "ad-image-replica", "ad-multi-ratio", "nine-grid-ad-replica", "persona-nine"}
    found = {s.name: s for s in load_skills() if s.name in names}
    assert set(found) == names, found.keys()
    for n, s in found.items():
        assert s.studio == "image", (n, s.studio)
        assert s.path is not None and s.path.name == n, (n, s.path)
        body = (s.path / "SKILL.md").read_text(encoding="utf-8")
        assert "mcp__image_agent__" not in body, n


def case_catalog_studio_filter():
    from fastapi.testclient import TestClient

    from server.app import app
    client = TestClient(app)
    r = client.get("/api/skills?studio=image")
    assert r.status_code == 200, r.text
    skills = r.json()["skills"]
    assert len(skills) >= 5
    assert all(s["studio"] == "image" for s in skills)
    names = {s["name"] for s in skills}
    assert {"ad-ecommerce-set", "ad-image-replica", "ad-multi-ratio",
            "nine-grid-ad-replica", "persona-nine"} <= names


def case_chat_persist_hook():
    from server.agent.asset_index import get_asset_index
    from server.routes.chat import _index_message_assets
    s = _session("sess-hook", "eve", ["image_generate"])
    m = _msg(3, [{"type": "image", "url": "https://cdn.example.com/hook.png"}])
    _index_message_assets(s, m)
    idx = get_asset_index()
    hit = [a for a in idx.list_assets(kind="image") if a["url"].endswith("hook.png")]
    assert hit and hit[0]["user_name"] == "eve", hit
    assert hit[0]["skill"] == "image_generate", hit


if __name__ == "__main__":
    check("index records/filters artifacts", case_index_record_and_filter)
    check("hidden/deleted not resurrected", case_hidden_not_resurrected)
    check("backfill dedupe", case_backfill_dedupe)
    check("assets API + admin manage", case_api_and_admin)
    check("chat persist hook records artifacts", case_chat_persist_hook)
    check("studio skill loader fields", case_skill_studio_fields)
    check("catalog studio filter", case_catalog_studio_filter)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {', '.join(failures)}")
        sys.exit(1)
    print("all asset checks passed")


def test_assets_suite() -> None:
    case_index_record_and_filter()
    case_hidden_not_resurrected()
    case_backfill_dedupe()
    case_api_and_admin()
    case_chat_persist_hook()
    case_skill_studio_fields()
    case_catalog_studio_filter()
