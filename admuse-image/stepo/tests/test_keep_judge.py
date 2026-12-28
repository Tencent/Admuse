from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from apo_kit.config import Config
from apo_kit.gate import full_r1_gate, r1_mode
from apo_kit.judge import parse_decision, _heuristic_keep
from apo_kit.scaffold import init_project


class KeepJudgeParseTest(unittest.TestCase):
    def test_json_line(self):
        out = parse_decision('{"decision":"KEEP","reasons":["两尺都升"]}')
        self.assertTrue(out["pass"])
        out = parse_decision('杂文\n```json\n{"decision":"REVERT","reasons":"一尺明显下跌"}\n```')
        self.assertFalse(out["pass"])


class CollapsedR1Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        path = self.tmp / "p" / "apo.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["metrics"].append({
            "id": "style",
            "title": "style",
            "role": "primary",
            "evaluator": "slogan",
        })
        data.setdefault("gate", {}).setdefault("full", {})["r1"] = {"mode": "collapsed", "vs": "mean"}
        path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
        self.cfg = Config(path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_mixed_continues(self):
        self.assertEqual(r1_mode(self.cfg), "collapsed")
        parents = [{"quality": 0.50, "style": 0.40, "generated": 1.0}]
        mixed = {"quality": 0.55, "style": 0.38, "generated": 1.0}
        self.assertTrue(full_r1_gate(self.cfg, mixed, parents)["pass"])
        both_down = {"quality": 0.40, "style": 0.30, "generated": 1.0}
        self.assertFalse(full_r1_gate(self.cfg, both_down, parents)["pass"])

    def test_always_runs_all_repeats_even_if_both_down(self):
        self.cfg.raw.setdefault("gate", {}).setdefault("full", {})["r1"] = {"mode": "always", "vs": "mean"}
        self.assertEqual(r1_mode(self.cfg), "always")
        parents = [{"quality": 0.50, "style": 0.40, "generated": 1.0}]
        both_down = {"quality": 0.40, "style": 0.30, "generated": 1.0}
        out = full_r1_gate(self.cfg, both_down, parents)
        self.assertTrue(out["pass"], out["reasons"])
        floor = {"quality": 0.40, "style": 0.30, "generated": 0.0}
        self.assertFalse(full_r1_gate(self.cfg, floor, parents)["pass"])


class HeuristicKeepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        self.cfg = Config(self.tmp / "p" / "apo.yaml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _user(self, q_delta: str, extra: str = "") -> str:
        return (
            "| 尺 | 角色 | parent 均 | 本刀均 | Δ | parent 三次 | 本刀三次 | parent 极差 | 本刀极差 |\n"
            f"| `quality` | primary | 50.0% | 52.0% | {q_delta} | 50% | 52% | 1.0pp | 1.0pp |\n"
            f"{extra}"
        )

    def test_up_keep(self):
        text = _heuristic_keep(self.cfg, self._user("+2.0pp"))
        self.assertIn("KEEP", text)

    def test_down_revert(self):
        text = _heuristic_keep(self.cfg, self._user("-3.0pp"))
        self.assertIn("REVERT", text)


class DualPrimaryHeuristicTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        path = self.tmp / "p" / "apo.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["metrics"].append({
            "id": "style",
            "title": "风格维度",
            "role": "primary",
            "evaluator": "slogan",
        })
        path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
        self.cfg = Config(path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _table(self, d1: str, d2: str) -> str:
        return (
            "| 尺 | 角色 | parent 均 | 本刀均 | Δ |\n"
            f"| `quality` | primary | 78.6% | 80.6% | {d1} |\n"
            f"| `style` | primary | 38.3% | 37.8% | {d2} |\n"
        )

    def test_slight_drop_keep(self):
        text = _heuristic_keep(self.cfg, self._table("+2.0pp", "-0.8pp"))
        self.assertIn("KEEP", text)

    def test_clear_drop_revert(self):
        text = _heuristic_keep(self.cfg, self._table("+4.0pp", "-5.0pp"))
        self.assertIn("REVERT", text)


class ToyLoopWithJudgeTest(unittest.TestCase):
    def test_judge_phase_keep(self):
        tmp = Path(tempfile.mkdtemp())
        old = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            init_project(tmp / "p", template="toy_slogan")
            path = tmp / "p" / "apo.yaml"
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data.setdefault("gate", {}).setdefault("full", {})["repeats"] = 3
            data["gate"]["judge"] = {"backend": "llm", "stages": ["final"]}
            path.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
            cfg = Config(path)
            from apo_kit.loop import Loop

            Loop(cfg).run(max_rounds=1)
            lineage = (tmp / "p" / "state" / "lineage.json").read_text(encoding="utf-8")
            self.assertIn('"decision": "KEEP"', lineage)
            self.assertTrue((tmp / "p" / "workspace" / "keep_judge").is_dir())
        finally:
            if old is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old
            shutil.rmtree(tmp, ignore_errors=True)
