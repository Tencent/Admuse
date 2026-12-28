"""Regression: `@@EVENT` marker parsing keeps the human-readable detail.

进度条能否显示「已用 83s · 当前条目生图中」取决于这里：
脚本的 ``detail`` 是字符串，早先的实现会把它丢掉，前端任务行只剩标题，
生成几分钟期间看起来像卡死。

Run:  /data/tmp/act-venv/bin/python tests/test_skill_event_marker.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

TMP = tempfile.mkdtemp(prefix="wbt-event-marker-")
os.environ.setdefault("ADCREATIVEBUDDY_DATA_ROOT", str(Path(TMP) / "data_root"))
os.environ.setdefault("E2B_API_KEY", "e2b_test")
os.environ.setdefault("E2B_TEMPLATE", "test-template")

from server.agent.sandbox import SandboxSession  # noqa: E402
from server.agent.skill_script import _emit_marker  # noqa: E402


def _session() -> tuple[SandboxSession, list[dict]]:
    """造一个最小会话，捕获 emitter 收到的 (type, label, detail)。"""
    captured: list[dict] = []
    s = SandboxSession(
        id="sbx-test", chat_session_id="sess-test", user_id="default",
        user_message_idx=0, webhook_token="t", webhook_secret="s",
    )
    s._emitter = lambda etype, label="", detail=None: captured.append(
        {"type": etype, "label": label, "detail": detail or {}})
    return s, captured


class EmitMarkerTest(unittest.TestCase):
    def test_string_detail_is_preserved(self) -> None:
        """脚本的 detail 是字符串时，必须原样进到前端 detail.detail。"""
        s, captured = _session()
        payload = {
            "type": "skill_stage", "skill": "industry-template-derive",
            "stage": 1, "total": 1, "title": "生成中 0/2", "status": "start",
            "detail": "完成 0 · 失败 0 · 已用 83s · 当前条目生图中", "percent": 0.0,
        }
        ok = _emit_marker("@@EVENT " + json.dumps(payload, ensure_ascii=False), s)

        self.assertTrue(ok)
        self.assertEqual(len(captured), 1)
        ev = captured[0]
        self.assertEqual(ev["type"], "skill_stage")
        self.assertEqual(ev["detail"]["title"], "生成中 0/2")
        self.assertEqual(ev["detail"]["percent"], 0.0)
        self.assertEqual(ev["detail"]["detail"],
                         "完成 0 · 失败 0 · 已用 83s · 当前条目生图中")

    def test_dict_detail_is_merged(self) -> None:
        """detail 是对象时作为结构化字段并入。"""
        s, captured = _session()
        payload = {
            "type": "skill_stage", "stage": 1, "total": 2,
            "detail": {"title": "生成中 1/2", "percent": 50.0},
        }
        self.assertTrue(_emit_marker("@@EVENT " + json.dumps(payload), s))
        ev = captured[0]["detail"]
        self.assertEqual(ev["title"], "生成中 1/2")
        self.assertEqual(ev["percent"], 50.0)

    def test_blank_detail_does_not_crash(self) -> None:
        s, captured = _session()
        payload = {"type": "skill_stage", "title": "开始执行", "detail": ""}
        self.assertTrue(_emit_marker("@@EVENT " + json.dumps(payload), s))
        self.assertEqual(captured[0]["detail"]["title"], "开始执行")

    def test_non_marker_line_ignored(self) -> None:
        s, captured = _session()
        self.assertFalse(_emit_marker("[21:56:36] 服务端返回：{...}", s))
        self.assertEqual(captured, [])

    def test_bad_json_ignored(self) -> None:
        s, captured = _session()
        self.assertFalse(_emit_marker("@@EVENT {not json", s))
        self.assertEqual(captured, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
